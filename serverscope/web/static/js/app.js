(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const list = document.getElementById('server-list');
  const history = document.getElementById('history-panel');
  const toastRegion = document.getElementById('toast-region');
  const counts = {
    servers: document.getElementById('server-count'),
    connected: document.getElementById('connected-count'),
    last: document.getElementById('last-audit')
  };
  let currentPlan = null;

  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[char]);

  async function request(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.method && options.method !== 'GET') headers['X-CSRF-Token'] = csrf;
    const response = await fetch(url, { credentials: 'same-origin', ...options, headers });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || '요청을 처리하지 못했습니다.');
    return body;
  }

  function toast(message) {
    const node = document.createElement('div');
    node.className = 'toast';
    node.textContent = message;
    toastRegion.append(node);
    window.setTimeout(() => node.remove(), 4200);
  }

  function formatDate(value) {
    return new Date(value).toLocaleDateString('ko-KR', { year: 'numeric', month: 'long', day: 'numeric' });
  }

  function renderPlan(plan) {
    currentPlan = plan;
    const limits = plan.limits;
    const usage = plan.usage;
    const serverPercent = Math.min(100, usage.eligible_servers / limits.servers * 100);
    const auditTotal = usage.audits_used + usage.audits_reserved;
    const auditPercent = Math.min(100, auditTotal / limits.audits * 100);

    document.getElementById('plan-title').textContent =
      plan.plan_name + ' 요금제 이용 중';
    document.getElementById('server-usage').textContent =
      usage.registered_servers + ' / ' + limits.servers;
    document.getElementById('server-usage-bar').style.width = serverPercent + '%';
    document.getElementById('server-usage-foot').textContent =
      '서버 ' + Math.max(0, limits.servers - usage.registered_servers) + '개 더 등록 가능';
    document.getElementById('audit-usage').textContent =
      auditTotal + ' / ' + limits.audits;
    document.getElementById('audit-usage-bar').style.width = auditPercent + '%';
    document.getElementById('audit-usage-foot').textContent =
      usage.audits_used + '회 차감 완료 · ' + usage.audits_reserved + '회 진행 또는 대기 중';
    document.getElementById('audit-remaining').textContent = usage.audits_remaining;
    document.getElementById('plan-period-note').textContent =
      '이용 기간: ' + formatDate(plan.period.start) + ' ~ ' + formatDate(plan.period.end) +
      ' · 검사 결과가 생성되면 1회 차감되며, 결과 생성 전 실패는 차감되지 않습니다.';
  }

  function renderServers(servers, plan) {
    counts.servers.textContent = servers.length;
    counts.connected.textContent = servers.filter((server) => server.bot_installed).length;
    document.getElementById('server-meta').textContent = servers.length + '개 서버';
    if (!servers.length) {
      list.innerHTML = '<div class="empty-state">관리 권한이 확인된 서버가 없습니다. 디스코드 계정의 서버 권한을 확인해 주세요.</div>';
      return;
    }
    const canRegister = plan.usage.registered_servers < plan.limits.servers;
    list.innerHTML = servers.map((server) => {
      const initial = escapeHtml(server.name.slice(0, 1).toUpperCase());
      const avatar = server.icon ? '<img src="' + escapeHtml(server.icon) + '" alt="">' : initial;
      const status = !server.bot_installed
        ? '<span class="status-dot offline"></span> 봇 미설치'
        : server.registered && !server.plan_eligible
          ? '<span class="status-dot pending"></span> 요금제 한도 초과'
          : server.registered
            ? '<span class="status-dot"></span> 등록됨'
            : '<span class="status-dot pending"></span> 등록 필요';
      const registerAction = server.registered
        ? '<button class="server-manage-button" data-unregister="' + escapeHtml(server.id) + '">등록 해제</button>'
        : '<button class="server-manage-button" data-register="' + escapeHtml(server.id) + '" ' +
          (!server.bot_installed || !canRegister ? 'disabled' : '') + '>' +
          (!server.bot_installed ? '봇 설치 필요' : canRegister ? '서버 등록' : '등록 한도 초과') + '</button>';
      const auditAction = '<button class="audit-button" data-audit="' + escapeHtml(server.id) + '" ' +
        (!server.bot_installed || !server.registered || !server.plan_eligible ? 'disabled' : '') + '>검사 실행</button>';
      return '<article class="server-row">' +
        '<div class="server-avatar">' + avatar + '</div>' +
        '<div class="server-info"><div class="server-name">' + escapeHtml(server.name) + '</div>' +
        '<div class="server-sub">' + (server.owner ? '서버 소유자' : '관리 권한 보유') + '</div></div>' +
        '<div class="server-status">' + status + '</div>' +
        '<div class="server-row-actions">' + registerAction + auditAction + '</div></article>';
    }).join('');
  }

  function severityLabel(value) {
    return ({ critical: '치명적', high: '높음', medium: '보통', low: '낮음', info: '정보' })[value] || value;
  }

  function showReport(report) {
    const backdrop = document.createElement('div');
    backdrop.className = 'report-backdrop';
    const score = report.score === null ? '—' : report.score;
    const countItems = [
      ['critical', '치명적'], ['high', '높음'], ['medium', '보통'], ['low', '낮음'], ['info', '정보']
    ];
    const countMarkup = countItems.map(([key, label]) =>
      '<span class="count-pill">' + label + ' ' + Number(report.counts?.[key] || 0) + '</span>'
    ).join('');
    const coverage = report.channel_coverage_percent;
    const partial = report.collection_complete ? '' :
      '<div class="partial-note"><strong>부분 검사</strong> · 채널 확인률 ' +
      (coverage === null || coverage === undefined ? '확인 불가' : Number(coverage) + '%') +
      '<br>전체 서버 점수는 산출하지 않았습니다. 확인된 범위에서 발견한 항목은 아래에 표시합니다.<br>' +
      (report.collection_notes || []).map(escapeHtml).join('<br>') + '</div>';
    const findings = (report.findings || []).map((item) =>
      '<article class="finding"><div class="finding-title">' + escapeHtml(item.title) +
      ' <span class="finding-severity">' + severityLabel(item.severity) + '</span></div>' +
      '<p>' + escapeHtml(item.description) + '</p>' +
      '<p class="recommendation">권장 조치 · ' + escapeHtml(item.recommendation) + '</p></article>'
    ).join('');
    backdrop.innerHTML = '<section class="report-dialog" role="dialog" aria-modal="true" aria-label="검사 결과">' +
      '<header class="report-head"><h3>' + escapeHtml(report.guild_name) +
      ' · 검사 결과</h3><button class="report-close" aria-label="닫기">×</button></header>' +
      '<div class="report-body">' + partial +
      '<div class="report-score">' + score + '<small>' +
      (report.score === null ? '점수 미산출' : '/ 100 · 설정 상태 점수') + '</small></div>' +
      '<div class="report-counts">' + countMarkup + '</div>' +
      '<div class="section-meta">역할 ' + report.scanned_roles + '개 · 채널 ' + report.scanned_channels +
      '개 · 제외 ' + report.skipped_channels + '개 · 채널 확인률 ' +
      (report.channel_coverage_percent === null || report.channel_coverage_percent === undefined
        ? '확인 불가' : Number(report.channel_coverage_percent) + '%') +
      ' · 검사 규칙 ' + escapeHtml(report.scoring_version) + '</div>' +
      (findings || '<div class="empty-state">발견된 항목이 없습니다.</div>') +
      '</div></section>';
    document.body.append(backdrop);
    const close = () => backdrop.remove();
    backdrop.querySelector('.report-close').addEventListener('click', close);
    backdrop.addEventListener('click', (event) => { if (event.target === backdrop) close(); });
    document.addEventListener('keydown', function onKey(event) {
      if (event.key === 'Escape') {
        close();
        document.removeEventListener('keydown', onKey);
      }
    });
  }

  function showComparison(data) {
    const backdrop = document.createElement('div');
    backdrop.className = 'report-backdrop';
    const delta = data.score_delta;
    const deltaLabel = delta === null ? '비교 불가' : (delta > 0 ? '+' : '') + delta + '점';
    const statusLabels = {
      new: '새로 발견', resolved: '해결됨', unchanged: '유지 중',
      not_confirmed: '해결 여부 확인 불가'
    };
    const statusOrder = ['new', 'not_confirmed', 'unchanged', 'resolved'];
    const summary = statusOrder.map((key) =>
      '<span class="count-pill">' + statusLabels[key] + ' ' + Number(data.counts[key] || 0) + '</span>'
    ).join('');
    const changes = (data.changes || []).map((item) =>
      '<article class="finding comparison-finding comparison-' + item.status + '">' +
      '<div class="finding-title">' + escapeHtml(item.title) +
      ' <span class="finding-severity">' + escapeHtml(statusLabels[item.status] || item.status) +
      '</span> <span class="finding-severity">' + severityLabel(item.severity) + '</span></div>' +
      '<p>' + escapeHtml(item.description) + '</p>' +
      (item.recommendation ? '<p class="recommendation">권장 조치 · ' + escapeHtml(item.recommendation) + '</p>' : '') +
      '</article>'
    ).join('');
    const partialNote = data.current_complete ? '' :
      '<div class="partial-note">최신 검사가 부분 검사라서 이전 항목 중 현재 결과에 나타나지 않은 항목은 해결로 확정하지 않았어.</div>';
    backdrop.innerHTML = '<section class="report-dialog" role="dialog" aria-modal="true" aria-label="검사 결과 비교">' +
      '<header class="report-head"><h3>' + escapeHtml(data.guild_name) + ' · 검사 결과 비교</h3>' +
      '<button class="report-close" aria-label="닫기">×</button></header><div class="report-body">' +
      '<div class="report-score">' + deltaLabel + '<small>이전 검사 대비 점수 변화</small></div>' +
      '<div class="section-meta">이전 ' + new Date(data.previous.created_at).toLocaleString('ko-KR') +
      ' · 최신 ' + new Date(data.current.created_at).toLocaleString('ko-KR') + '</div>' +
      '<div class="report-counts">' + summary + '</div>' + partialNote +
      (changes || '<div class="empty-state">비교할 검사 항목이 없습니다.</div>') +
      '</div></section>';
    document.body.append(backdrop);
    const close = () => backdrop.remove();
    backdrop.querySelector('.report-close').addEventListener('click', close);
    backdrop.addEventListener('click', (event) => { if (event.target === backdrop) close(); });
    document.addEventListener('keydown', function onKey(event) {
      if (event.key === 'Escape') { close(); document.removeEventListener('keydown', onKey); }
    });
  }

  async function loadScheduledAudits(servers, plan) {
    const panel = document.getElementById('scheduled-audit-panel');
    if (!panel) return;
    if (plan.plan !== 'pro') {
      panel.innerHTML = '<div class="schedule-locked"><strong>자동 정기 검사는 PRO 전용 기능이야.</strong>' +
        '<p>매일 또는 매주 서버 검사를 예약하고, 검사 기록을 자동으로 쌓을 수 있어.</p>' +
        '<a class="plan-manage-link" href="/pricing">PRO 요금제 확인하기 ↗</a></div>';
      return;
    }
    try {
      const data = await request('/api/scheduled-audits');
      const schedules = new Map((data.schedules || []).map((item) => [item.guild_id, item]));
      const eligible = servers.filter((server) => server.registered && server.plan_eligible && server.bot_installed);
      if (!eligible.length) {
        panel.innerHTML = '<div class="empty-state">정기 검사를 설정하려면 봇이 설치된 등록 서버가 필요해.</div>';
        return;
      }
      panel.innerHTML = '<div class="schedule-list">' + eligible.map((server) => {
        const item = schedules.get(server.id);
        const frequency = item?.frequency || 'weekly';
        const time = item?.run_time || '09:00';
        const next = item?.next_run_at ? new Date(item.next_run_at).toLocaleString('ko-KR') : '저장 후 표시';
        const status = !item ? '예약 없음' : item.active
          ? ({queued:'검사 대기 중',retry_pending:'실패 재시도 대기 중',quota_wait:'월 검사 횟수 초기화 대기',bot_unavailable:'봇 연결 대기',waiting:'예약 활성화',paused:'일시정지'}[item.last_status] || '예약 활성화')
          : item.last_status === 'pro_required' ? 'PRO 이용 필요' : '일시정지';
        return '<article class="schedule-card" data-schedule-guild="' + escapeHtml(server.id) + '">' +
          '<div class="schedule-card-head"><strong>' + escapeHtml(server.name) + '</strong><span>' + status + '</span></div>' +
          '<div class="schedule-controls"><label>주기<select data-schedule-frequency><option value="daily" ' + (frequency==='daily'?'selected':'') + '>매일</option><option value="weekly" ' + (frequency==='weekly'?'selected':'') + '>매주 월요일</option></select></label>' +
          '<label>검사 시간<input type="time" data-schedule-time value="' + escapeHtml(time) + '"></label>' +
          '<button type="button" class="schedule-save-button" data-schedule-save>' + (item?.active ? '예약 변경' : '예약 시작') + '</button>' +
          (item?.active ? '<button type="button" class="schedule-pause-button" data-schedule-pause>일시정지</button>' : '') +
          '</div><div class="schedule-next">다음 검사 · ' + next + ' (한국 시간 기준)</div></article>';
      }).join('') + '</div>';
    } catch (error) {
      panel.innerHTML = '<div class="empty-state">' + escapeHtml(error.message) + '</div>';
    }
  }

  async function loadHistory() {
    const data = await request('/api/audit-history');
    const audits = (data.audits || []).slice(0, 8);
    counts.last.textContent = audits.length ? '기록 있음' : '기록 없음';
    if (!audits.length) {
      history.innerHTML = '<div class="empty-state">아직 저장된 검사 기록이 없습니다.</div>';
      return;
    }
    history.innerHTML = audits.map((audit) => {
      const chargeLabel = audit.quota_status === 'consumed' ? '검사 1회 차감'
        : audit.quota_status === 'released' ? '차감 없음'
        : audit.quota_status === 'reserved' ? '차감 정산 중'
        : '차감 정보 없음';
      const chargeClass = audit.quota_status === 'consumed' ? 'charged'
        : audit.quota_status === 'released' ? 'not-charged' : 'charge-unknown';
      const compareButton = currentPlan?.plan === 'pro'
        ? '<button class="history-compare-button" type="button" data-audit-compare="' + escapeHtml(audit.id) + '">이전 검사와 비교</button>'
        : '';
      return '<div class="history-row"><div class="history-main"><div class="history-name">' + escapeHtml(audit.guild_name) +
        '</div><div class="history-date">' + new Date(audit.created_at).toLocaleString('ko-KR') +
        '</div><span class="history-charge ' + chargeClass + '">' + chargeLabel + '</span></div>' +
        '<div class="history-score">' + (audit.score === null ? '—' : audit.score + '/100') +
        '</div><div class="history-actions"><button class="history-view-button" type="button" data-audit-result="' + escapeHtml(audit.id) +
        '">검사 결과 보기 <span aria-hidden="true">↗</span></button>' + compareButton + '</div></div>';
    }).join('');
  }

  async function refreshDashboard() {
    const [guildData, plan] = await Promise.all([
      request('/api/guilds'),
      request('/api/plan')
    ]);
    renderPlan(plan);
    renderServers(guildData.guilds, plan);
    await Promise.all([loadHistory(), loadScheduledAudits(guildData.guilds, plan)]);
  }

  document.getElementById('scheduled-audit-panel')?.addEventListener('click', async (event) => {
    const save = event.target.closest('[data-schedule-save]');
    const pause = event.target.closest('[data-schedule-pause]');
    if (!save && !pause) return;
    const card = event.target.closest('[data-schedule-guild]');
    const guildId = card?.dataset.scheduleGuild;
    if (!guildId) return;
    const button = save || pause;
    button.disabled = true;
    try {
      if (save) {
        await request('/api/scheduled-audits/' + encodeURIComponent(guildId), {
          method: 'POST',
          headers: {'Content-Type':'application/json'},
          body: JSON.stringify({
            frequency: card.querySelector('[data-schedule-frequency]').value,
            run_time: card.querySelector('[data-schedule-time]').value
          })
        });
        toast('자동 정기 검사를 예약했어.');
      } else {
        await request('/api/scheduled-audits/' + encodeURIComponent(guildId), {method:'DELETE'});
        toast('정기 검사를 일시정지했어.');
      }
      await refreshDashboard();
    } catch (error) {
      toast(error.message);
      button.disabled = false;
    }
  });

  history?.addEventListener('click', async (event) => {
    const compareButton = event.target.closest('[data-audit-compare]');
    if (compareButton) {
      compareButton.disabled = true;
      try {
        const data = await request('/api/audits/' + encodeURIComponent(compareButton.dataset.auditCompare) + '/compare');
        showComparison(data);
      } catch (error) {
        toast(error.message);
      } finally {
        compareButton.disabled = false;
      }
      return;
    }
    const button = event.target.closest('[data-audit-result]');
    if (!button) return;
    button.disabled = true;
    try {
      const data = await request('/api/audits/' + encodeURIComponent(button.dataset.auditResult));
      showReport(data.report);
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
      button.innerHTML = '검사 결과 보기 <span aria-hidden="true">↗</span>';
    }
  });

  list?.addEventListener('click', async (event) => {
    const registerButton = event.target.closest('[data-register]');
    const unregisterButton = event.target.closest('[data-unregister]');
    if (registerButton || unregisterButton) {
      const button = registerButton || unregisterButton;
      const guildId = registerButton ? registerButton.dataset.register : unregisterButton.dataset.unregister;
      button.disabled = true;
      try {
        if (registerButton) {
          await request('/api/guilds/' + encodeURIComponent(guildId) + '/register', { method: 'POST' });
          toast('서버를 등록했습니다.');
        } else {
          if (!window.confirm('이 서버의 등록을 해제할까? 검사 기록은 삭제되지 않아.')) {
            button.disabled = false;
            return;
          }
          await request('/api/guilds/' + encodeURIComponent(guildId) + '/register', { method: 'DELETE' });
          toast('서버 등록을 해제했습니다.');
        }
        await refreshDashboard();
      } catch (error) {
        toast(error.message);
        button.disabled = false;
      }
      return;
    }

    const button = event.target.closest('[data-audit]');
    if (!button) return;
    const guildId = button.dataset.audit;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = '검사 중…';
    try {
      const queued = await request('/api/guilds/' + encodeURIComponent(guildId) + '/audit', { method: 'POST' });
      button.textContent = '검사 대기 중…';
      let result = null;
      const deadline = Date.now() + 120000;
      while (Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
        const status = await request('/api/audit-jobs/' + encodeURIComponent(queued.job_id));
        if (status.status === 'completed') {
          result = status;
          break;
        }
        if (status.status === 'failed') {
          throw new Error(status.detail || '검사에 실패했습니다.');
        }
        button.textContent = status.status === 'processing' ? '검사 중…' : '검사 대기 중…';
      }
      if (!result) throw new Error('검사 응답이 지연되고 있습니다. 잠시 후 검사 기록을 새로고침해 주세요.');
      showReport(result.report);
      toast(result.report.collection_complete ? '검사 결과를 저장했습니다. 검사 1회가 차감되었습니다.' : '부분 검사 결과를 저장했습니다. 검사 1회가 차감되었습니다.');
      await refreshDashboard();
    } catch (error) {
      toast(error.message);
      try { await refreshDashboard(); } catch (_) {}
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  });

  async function init() {
    // The public landing page has no dashboard widgets; still allow the account toolbar below to initialize.
    if (!list || !history || !counts.servers || !counts.connected || !counts.last) return;
    try {
      await refreshDashboard();
    } catch (error) {
      list.innerHTML = '<div class="empty-state">' + escapeHtml(error.message) + '</div>';
      toast(error.message);
    }
  }
  init();

  const revealTargets = document.querySelectorAll(
    '.page-heading, .summary-card, .content-section, .server-row, .welcome-panel, .plan-usage-panel'
  );
  revealTargets.forEach((element) => element.classList.add('reveal'));
  if ('IntersectionObserver' in window) {
    const revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.08, rootMargin: '0px 0px -24px 0px' });
    revealTargets.forEach((element) => revealObserver.observe(element));
  } else {
    revealTargets.forEach((element) => element.classList.add('is-visible'));
  }

  const logout = document.getElementById('logout-form');
  logout?.addEventListener('submit', (event) => {
    event.preventDefault();
    const formData = new FormData(logout);
    const body = new URLSearchParams();
    for (const [key, value] of formData.entries()) body.append(key, String(value));
    fetch('/auth/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString(),
      credentials: 'same-origin',
      cache: 'no-store'
    }).then(async (response) => {
      if (!response.ok) throw new Error('로그아웃을 완료하지 못했습니다.');
      window.location.replace('/');
    }).catch((error) => {
      toast(error.message || '로그아웃을 완료하지 못했습니다.');
    });
  });
})();
