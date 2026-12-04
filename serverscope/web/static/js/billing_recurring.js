(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const startButton = document.getElementById('start-recurring');
  const cancelButton = document.getElementById('cancel-recurring');
  const consent = document.getElementById('recurring-consent');
  const status = document.getElementById('recurring-status-message');

  const setStatus = (message) => {
    if (status) status.textContent = message;
  };

  const query = new URLSearchParams(window.location.search);
  const stateMessages = {
    active: '자동 갱신이 정상적으로 등록되었습니다.',
    cancelled: '카드 등록이 취소되었습니다. 자동결제는 등록되지 않았습니다.',
    unavailable: '자동결제 테스트 설정이 비활성화되어 있습니다.',
    invalid: '등록 정보를 확인하지 못했습니다. 구독 상태를 확인해 주세요.',
    'provider-rejected': '결제 제공업체가 카드 등록을 승인하지 않았습니다.',
    'provider-error': '카드 등록 상태를 확인하지 못했습니다. 잠시 후 다시 확인해 주세요.',
    pending: '첫 결제 확인이 진행 중입니다. 중복 등록을 시도하지 말고 잠시 후 새로고침해 주세요.',
    'charge-failed': '첫 결제가 승인되지 않았습니다. 구독 상태를 확인해 주세요.'
  };
  if (query.get('recurring') && stateMessages[query.get('recurring')]) {
    setStatus(stateMessages[query.get('recurring')]);
  }

  if (startButton) {
    startButton.addEventListener('click', async () => {
      if (!consent?.checked) {
        setStatus('자동 결제 금액과 주기를 확인하고 동의 항목을 선택해 주세요.');
        return;
      }
      startButton.disabled = true;
      setStatus('카드 등록 정보를 준비하고 있습니다.');
      try {
        const response = await fetch('/api/billing/subscription/auth', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-CSRF-Token': csrf }
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || '카드 등록을 시작하지 못했습니다.');
        if (typeof window.TossPayments !== 'function') {
          throw new Error('토스페이먼츠 SDK를 불러오지 못했습니다. 페이지를 새로고침해 주세요.');
        }

        const tossPayments = window.TossPayments(data.clientKey);
        const payment = tossPayments.payment({ customerKey: data.customerKey });
        await payment.requestBillingAuth({
          method: 'CARD',
          successUrl: data.successUrl,
          failUrl: data.failUrl
        });
      } catch (error) {
        setStatus(error?.message || '카드 등록 중 오류가 발생했습니다.');
        startButton.disabled = false;
      }
    });
  }

  if (cancelButton) {
    cancelButton.addEventListener('click', async () => {
      if (!window.confirm('자동 갱신을 해지할까요? 현재 결제된 이용 기간은 종료일까지 유지되고, 다음 자동 결제부터 중단됩니다.')) {
        return;
      }
      cancelButton.disabled = true;
      setStatus('자동 갱신 해지를 요청하고 있습니다.');
      try {
        const response = await fetch('/api/billing/subscription/cancel', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-CSRF-Token': csrf }
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || '자동 갱신을 해지하지 못했습니다.');
        setStatus('자동 갱신이 해지되었습니다. 현재 이용 기간은 종료일까지 유지됩니다.');
        window.location.reload();
      } catch (error) {
        setStatus(error?.message || '해지 상태를 확인하지 못했습니다.');
        cancelButton.disabled = false;
      }
    });
  }
})();
