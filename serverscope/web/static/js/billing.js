(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const loadButton = document.getElementById('load-payment');
  const payButton = document.getElementById('start-payment');
  const status = document.getElementById('payment-status');
  if (!loadButton || !payButton || !status) return;

  let order = null;
  let widgets = null;

  const setStatus = (message) => { status.textContent = message; };

  async function loadCheckout() {
    loadButton.disabled = true;
    setStatus('결제 정보를 준비하고 있습니다.');
    try {
      const response = await fetch('/api/payments/orders', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-CSRF-Token': csrf }
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || '결제 정보를 불러오지 못했습니다.');
      if (typeof window.TossPayments !== 'function') {
        throw new Error('토스페이먼츠 결제 SDK를 불러오지 못했습니다. 페이지를 새로고침해 주세요.');
      }

      order = data;
      const tossPayments = window.TossPayments(order.clientKey);
      widgets = tossPayments.widgets({ customerKey: order.customerKey });
      await widgets.setAmount(order.amount);
      await Promise.all([
        widgets.renderPaymentMethods({ selector: '#payment-method' }),
        widgets.renderAgreement({ selector: '#payment-agreement' })
      ]);
      loadButton.hidden = true;
      payButton.hidden = false;
      setStatus('결제 수단과 약관을 확인한 뒤 테스트 결제를 진행해 주세요.');
    } catch (error) {
      setStatus(error.message || '결제 준비 중 오류가 발생했습니다.');
      loadButton.disabled = false;
    }
  }

  async function startPayment() {
    if (!order || !widgets) return;
    payButton.disabled = true;
    setStatus('토스페이먼츠 결제창을 여는 중입니다.');
    try {
      await widgets.requestPayment({
        orderId: order.orderId,
        orderName: order.orderName,
        successUrl: order.successUrl,
        failUrl: order.failUrl
      });
    } catch (error) {
      setStatus(error?.message || '결제 요청을 시작하지 못했습니다.');
      payButton.disabled = false;
    }
  }

  loadButton.addEventListener('click', loadCheckout);
  payButton.addEventListener('click', startPayment);
})();
