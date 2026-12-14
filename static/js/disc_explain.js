/* 공시 AI 해설 (sa-v234, 시안 A · 인라인 아코디언형)
 * 발굴 > 공시(#dsList) · 종목 상세 최근 주요 공시(#discBlock) 공용. 전역 window.DiscExplain.
 * - 서버 응답 문자열은 전부 esc() 로 이스케이프, tone · metrics[].tone 은 화이트리스트만 클래스에 씀
 * - 원문 발췌는 서버가 보내지 않고 화면에도 없음
 * - 같은 페이지 안 접기/펼치기는 Map 메모리 캐시로 재요청 없음
 */
(function () {
  'use strict';
  const TONES = ['positive_catalyst', 'shareholder_return', 'dilution_warn', 'mixed', 'neutral_check'];
  const MTONES = ['pos', 'neg', 'warn', 'neu'];
  const TIMEOUT_MS = 45000;
  const MEM = new Map();            // 공시 id → explain
  const PENDING = new Map();        // 공시 id → Promise (같은 공시 연타 방지)

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"'`]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;' }[c]));
  }
  const safeUrl = (u) => (/^https:\/\//i.test(u || '') ? esc(u) : '');
  const idOk = (id) => /^\d{1,12}$/.test(String(id));

  function label(cachedFlag) { return cachedFlag ? '해설 보기 · 캐시' : 'AI 해설'; }

  // 카드에 넣을 버튼 + 빈 아코디언 패널. ctx: 'ds' | 'sd' (페이지별 id 접두사)
  function controls(item, ctx) {
    if (!item || !idOk(item.id)) return { button: '', panel: '' };
    const pid = `dx-${ctx || 'p'}-${item.id}`;
    const has = !!item.has_ai_explain || MEM.has(String(item.id));
    return {
      button: `<button type="button" class="dx-btn${has ? ' is-cached' : ''}" data-dx="${esc(item.id)}" aria-expanded="false" aria-controls="${pid}">`
        + `<span class="dx-ico" aria-hidden="true">✦</span><span class="dx-lbl">${label(has)}</span></button>`,
      panel: `<div class="dx-panel" id="${pid}" role="region" aria-label="공시 AI 해설" hidden></div>`,
    };
  }

  function vBadge(ex) {
    if (ex.source_scope === 'metadata_only') return '<span class="dx-vb is-meta">제목·요약 기반 해설</span>';
    if (!ex.num_verified || ex.num_verified.ok === false) return '<span class="dx-vb is-warn">일부 수치 원문 확인 필요</span>';
    return '<span class="dx-vb is-ok">수치 원문 대조 완료</span>';
  }

  function render(ex) {
    const tone = TONES.includes(ex.tone) ? ex.tone : 'neutral_check';
    const metrics = (Array.isArray(ex.metrics) ? ex.metrics : []).slice(0, 3).map((m) => {
      const mt = MTONES.includes(m && m.tone) ? m.tone : 'neu';
      return `<span class="dx-chip dx-chip--${mt}"><em>${esc(m && m.label)}</em><b>${esc(m && m.value)}</b></span>`;
    }).join('');
    const url = safeUrl(ex.source_url);
    const src = ex.source === 'SEC' ? 'SEC' : 'DART';
    return `<div class="dx-head"><span class="dx-tone dx-tone--${tone}">${esc(ex.tone_label || '')}</span>`
      + `<p class="dx-verdict">${esc(ex.verdict || '')}</p></div>`
      + (metrics ? `<div class="dx-metrics">${metrics}</div>` : '')
      + `<div class="dx-points"><div class="dx-pt"><h4>핵심 의미</h4><p>${esc(ex.meaning || '')}</p></div>`
      + `<div class="dx-pt dx-pt--risk"><h4>챙겨볼 리스크</h4><p>${esc(ex.risk || '')}</p></div></div>`
      + `<div class="dx-foot">${vBadge(ex)}<span class="dx-note">공시 접수 시점 기준 · 이후 정정공시가 있을 수 있습니다</span>`
      + (url ? `<a class="dx-src" href="${url}" target="_blank" rel="noopener noreferrer">${src} 원문 ↗</a>` : '') + '</div>';
  }

  function msg(text, cls) { return `<p class="dx-msg ${cls || ''}">${esc(text)}</p>`; }

  async function fetchExplain(id) {
    if (PENDING.has(id)) return PENDING.get(id);
    const p = (async () => {
      const ctrl = window.AbortController ? new AbortController() : null;
      const timer = ctrl ? setTimeout(() => ctrl.abort(), TIMEOUT_MS) : null;
      try {
        const r = await fetch(`/api/disclosures/${encodeURIComponent(id)}/explain`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}', credentials: 'same-origin',
          signal: ctrl ? ctrl.signal : undefined,
        });
        const j = await r.json().catch(() => ({}));
        if (r.ok && j && j.ok && j.explain) return { ok: true, explain: j.explain };
        return { ok: false, status: r.status, error: (j && j.error) || `해설을 불러오지 못했어요 (${r.status})`, login: !!(j && j.login_required) };
      } catch (e) {
        if (e && e.name === 'AbortError') return { ok: false, error: '응답이 지연되고 있어요. 잠시 후 다시 눌러 캐시된 해설을 확인해 주세요.' };
        return { ok: false, error: '네트워크 오류로 해설을 불러오지 못했어요.' };
      } finally {
        if (timer) clearTimeout(timer);
        PENDING.delete(id);
      }
    })();
    PENDING.set(id, p);
    return p;
  }

  function markCached(id) {
    document.querySelectorAll(`.dx-btn[data-dx="${CSS && CSS.escape ? CSS.escape(id) : id}"]`).forEach((b) => {
      b.classList.add('is-cached');
      const l = b.querySelector('.dx-lbl');
      if (l) l.textContent = label(true);
    });
  }

  // 클릭 위임 처리. 해설 버튼을 눌렀으면 true (호출 쪽은 다른 처리를 건너뛸 수 있음)
  function handleClick(e) {
    const lg = e && e.target && e.target.closest ? e.target.closest('.dx-login') : null;
    if (lg) {                                   // 종목 상세는 로그인 모달, 그 외 화면은 구글 로그인으로
      e.preventDefault();
      if (typeof window.openLoginModal === 'function') window.openLoginModal();
      else location.href = '/auth/google';
      return true;
    }
    const btn = e && e.target && e.target.closest ? e.target.closest('.dx-btn') : null;
    if (!btn) return false;
    e.preventDefault();
    const id = btn.dataset.dx;
    const panel = document.getElementById(btn.getAttribute('aria-controls'));
    if (!idOk(id) || !panel) return true;
    const open = btn.getAttribute('aria-expanded') === 'true';
    if (open) { btn.setAttribute('aria-expanded', 'false'); panel.hidden = true; return true; }
    btn.setAttribute('aria-expanded', 'true');
    panel.hidden = false;
    if (MEM.has(id)) { panel.innerHTML = render(MEM.get(id)); return true; }
    panel.setAttribute('aria-busy', 'true');
    panel.setAttribute('aria-live', 'polite');
    panel.innerHTML = '<div class="dx-loading"><span class="dx-spin" aria-hidden="true"></span>공시 원문을 확인하고 해설을 만드는 중이에요…</div>';
    btn.disabled = true;
    fetchExplain(id).then((res) => {
      btn.disabled = false;
      panel.removeAttribute('aria-busy');
      if (res.ok) {
        MEM.set(id, res.explain);
        markCached(id);
        panel.innerHTML = render(res.explain);
      } else if (res.login) {
        panel.innerHTML = msg(res.error, 'is-login') + '<button type="button" class="dx-login">로그인하기</button>';
      } else {
        panel.innerHTML = msg(res.error, 'is-err');
      }
    });
    return true;
  }

  // 컨테이너에 1번만 위임 연결 (종목 전환으로 다시 그려도 중복 없음)
  function bind(root) {
    if (!root || root.dataset.dxBound === '1') return;
    root.dataset.dxBound = '1';
    root.addEventListener('click', handleClick);
  }

  window.DiscExplain = { controls, handleClick, bind, render, esc, _mem: MEM };
})();
