/* C.books 독자 리뷰 — 책 페이지(쓰기·목록·신고), 홈(새 리뷰), 내 정보(내 리뷰), 운영자(검수)
   데이터: Supabase 함수 book_reviews / recent_reviews / my_reviews / submit_review / delete_my_review /
          report_review / admin_reviews / admin_set_review  (supabase/reviews.sql) */
(function () {
  'use strict';
  var CFG = window.SHOP || {}, ROOT = CFG.root || '', IDX = CFG.idx || '';
  var TAGS = CFG.reviewTags || [];
  var PEN_KEY = 'cbooks-pen';

  function $(s, el) { return (el || document).querySelector(s); }
  function $$(s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function paras(s) { return String(s || '').split(/\n\s*\n|\r?\n/).filter(function (x) { return x.trim(); }).map(function (x) { return '<p>' + esc(x) + '</p>'; }).join(''); }
  function day(s) { if (!s) return ''; var d = new Date(s); return d.getFullYear() + '. ' + (d.getMonth() + 1) + '. ' + d.getDate() + '.'; }
  function toast(m) { var t = $('#toast'); if (!t) return alert(m); t.textContent = m; t.classList.add('show'); setTimeout(function () { t.classList.remove('show'); }, 2800); }
  function errMsg(e) { return (e && (e.message || e.error_description)) || '잠시 후 다시 시도해 주세요'; }
  function getPen() { try { return localStorage.getItem(PEN_KEY) || ''; } catch (e) { return ''; } }
  function setPen(v) { try { localStorage.setItem(PEN_KEY, v); } catch (e) {} }
  function bookUrl(isbn) { return ROOT + 'b/' + encodeURIComponent(isbn) + '/' + IDX; }
  var STATUS = { pending: ['검수 중', '운영자가 확인한 뒤 공개돼요'], published: ['공개', ''], hidden: ['숨김', '운영 원칙에 따라 숨겨졌어요'], rejected: ['반려', '고쳐서 다시 보내면 다시 확인해요'] };

  function tagChips(tags) {
    return (tags || []).length ? '<span class="rv-tags">' + tags.map(function (t) { return '<span class="rv-tag">' + esc(t) + '</span>'; }).join('') + '</span>' : '';
  }

  // 리뷰 한 편
  function reviewCard(r, opts) {
    opts = opts || {};
    var book = opts.withBook ? '<a class="rv-book" href="' + bookUrl(r.isbn13) + '">' +
      (r.book && r.book.cover ? '<img class="cover xs" src="' + esc(r.book.cover) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="cover xs nocover"></div>') +
      '<span>' + esc(r.book && r.book.title || '책 보기') + '</span></a>' : '';
    var long = r.body ? '<details class="rv-long"><summary>' + esc(r.title || '긴 리뷰 읽기') + '</summary><div class="prose">' + paras(r.body) + '</div></details>' : '';
    return '<article class="rv" id="rv-' + esc(r.id) + '">' + book +
      '<div class="rv-main">' +
      '<blockquote class="rv-one">' + esc(r.oneliner) + '</blockquote>' +
      (tagChips(r.tags) ? '<p class="rv-for"><small>이런 분께 권해요</small>' + tagChips(r.tags) + '</p>' : '') +
      long +
      '<footer><b>' + esc(r.pen_name) + '</b><time>' + day(r.published_at) + (r.edited ? ' · 고침' : '') + '</time>' +
      (r.received_copy ? '<span class="rv-gift" title="리뷰어가 출판사나 저자에게 책을 받았어요">책을 받고 쓴 리뷰</span>' : '') +
      (opts.report ? '<button class="linkish" data-report="' + esc(r.id) + '">신고</button>' : '') + '</footer>' +
      '</div></article>';
  }

  function qbReady() {
    if (!window.QB) return Promise.resolve(null);
    return window.QB.ready.then(function () { return window.QB; });
  }

  // ───────── 책 페이지 ─────────
  var box = $('#reviews[data-isbn]');
  if (box) {
    var isbn = box.getAttribute('data-isbn');
    var list = $('#rv-list', box), sum = $('#rv-sum', box), act = $('#rv-act', box), formWrap = $('#rv-form-wrap', box);
    var mine = null, reviews = [];

    function drawList() {
      var counts = {};
      reviews.forEach(function (r) { (r.tags || []).forEach(function (t) { counts[t] = (counts[t] || 0) + 1; }); });
      var top = Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; }).slice(0, 5);
      sum.innerHTML = reviews.length
        ? '<span><b>' + reviews.length + '</b>편</span>' + (top.length ? '<small class="muted">이런 분께 권해요</small>' + top.map(function (t) { return '<span class="rv-tag">' + esc(t) + ' <small>' + counts[t] + '</small></span>'; }).join('') : '')
        : '아직 독자 리뷰가 없어요. 첫 리뷰를 남겨 주세요.';
      list.innerHTML = reviews.map(function (r) { return reviewCard(r, { report: true }); }).join('');
    }

    function drawMine() {
      if (!mine) return '';
      var st = STATUS[mine.status] || [mine.status, ''];
      return '<div class="rv-mine st-' + esc(mine.status) + '"><span class="badge">내 리뷰 · ' + esc(st[0]) + '</span> <small class="muted">' + esc(mine.mod_note || st[1]) + '</small>' +
        (mine.status === 'published' ? '' : '<blockquote class="rv-one">' + esc(mine.oneliner) + '</blockquote>') + '</div>';
    }

    function drawAction(qb) {
      if (!qb) { act.innerHTML = '<p class="muted small">리뷰 쓰기를 준비하고 있어요.</p>'; return; }
      var S = qb.state();
      if (!S.user) {
        act.innerHTML = '<a class="btn primary" href="' + qb.loginUrl() + '">로그인하고 리뷰 쓰기</a> <small class="muted">카카오·구글 계정으로 바로 시작해요</small>';
        return;
      }
      act.innerHTML = drawMine() + '<button class="btn primary" data-rv-open>' + (mine ? '내 리뷰 고치기' : '리뷰 쓰기') + '</button>' +
        (mine ? ' <button class="btn ghost small" data-rv-del>지우기</button>' : '');
    }

    function openForm() {
      var m = mine || {};
      var picked = m.tags || [];
      formWrap.innerHTML = '<form id="rv-form" class="order rv-form" novalidate>' +
        '<label>필명<input name="pen_name" maxlength="20" required placeholder="리뷰에 보일 이름 (실명이 아니어도 돼요)" value="' + esc(m.pen_name || getPen()) + '"></label>' +
        '<label>한 줄평 <small class="muted"><span data-count>0</span>/140</small><textarea name="oneliner" maxlength="140" rows="2" required placeholder="이 책을 한 문장으로 권한다면?">' + esc(m.oneliner || '') + '</textarea></label>' +
        '<fieldset class="rv-pick"><legend>이런 분께 권해요 <small class="muted">3개까지</small></legend>' +
        TAGS.map(function (t) { return '<label class="chip"><input type="checkbox" name="tag" value="' + esc(t) + '"' + (picked.indexOf(t) >= 0 ? ' checked' : '') + '><span>' + esc(t) + '</span></label>'; }).join('') + '</fieldset>' +
        '<details class="rv-more"' + (m.body ? ' open' : '') + '><summary>긴 리뷰도 쓰기 (선택)</summary>' +
        '<label>제목<input name="title" maxlength="80" value="' + esc(m.title || '') + '"></label>' +
        '<label>리뷰<textarea name="body" rows="9" maxlength="20000" placeholder="어떤 책인지, 누구와 어떻게 읽으면 좋은지, 마음에 남은 대목은 무엇인지 자유롭게 적어 주세요. (50자 이상)">' + esc(m.body || '') + '</textarea></label></details>' +
        '<label class="check"><input type="checkbox" name="received_copy"' + (m.received_copy ? ' checked' : '') + '> 출판사나 저자에게 이 책을 받았어요 <small class="muted">(리뷰에 함께 표시돼요)</small></label>' +
        '<p class="muted small">처음 쓰는 리뷰는 운영자가 확인한 뒤 공개돼요. 공개된 리뷰가 3편이 되면 그다음부터는 바로 공개돼요. <a href="' + ROOT + 'guide/reviews/' + IDX + '" target="_blank">리뷰 안내</a></p>' +
        '<div class="row"><button class="btn primary" type="submit">' + (mine ? '고쳐서 보내기' : '리뷰 보내기') + '</button><button class="btn ghost" type="button" data-rv-close>닫기</button></div></form>';
      var f = $('#rv-form'), cnt = $('[data-count]', f);
      function counter() { cnt.textContent = f.oneliner.value.length; }
      f.oneliner.addEventListener('input', counter); counter();
      f.addEventListener('change', function (ev) {
        if (ev.target.name === 'tag' && $$('input[name=tag]:checked', f).length > 3) { ev.target.checked = false; toast('태그는 3개까지 고를 수 있어요'); }
      });
      f.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var p = { isbn13: isbn, pen_name: f.pen_name.value.trim(), oneliner: f.oneliner.value.trim(), title: f.title.value.trim(), body: f.body.value.trim(),
                  tags: $$('input[name=tag]:checked', f).map(function (x) { return x.value; }), received_copy: f.received_copy.checked };
        if (!p.pen_name) return toast('필명을 적어 주세요');
        if (p.oneliner.length < 5) return toast('한 줄평을 5자 이상 적어 주세요');
        if (p.body && p.body.length < 50) return toast('긴 리뷰는 50자 이상 적어 주세요');
        var btn = $('button[type=submit]', f); btn.disabled = true;
        window.QB.rpc('submit_review', { p: p }).then(function (r) {
          setPen(p.pen_name);
          toast(r.status === 'published' ? '리뷰를 공개했어요' : '리뷰를 보냈어요. 확인한 뒤 공개할게요');
          formWrap.innerHTML = ''; load();
        }).catch(function (e) { btn.disabled = false; toast(errMsg(e)); });
      });
      f.oneliner.focus();
    }

    function load() {
      return qbReady().then(function (qb) {
        if (!qb) { drawAction(null); sum.textContent = ''; return; }
        return qb.rpc('book_reviews', { p_isbn: isbn }).then(function (d) {
          reviews = d.reviews || []; mine = d.mine || null;
          drawList(); drawAction(qb);
        });
      }).catch(function (e) { console.error(e); sum.textContent = '리뷰를 불러오지 못했어요. 잠시 후 다시 열어 주세요.'; act.innerHTML = ''; });
    }

    box.addEventListener('click', function (ev) {
      if (ev.target.closest('[data-rv-open]')) { openForm(); return; }
      if (ev.target.closest('[data-rv-close]')) { formWrap.innerHTML = ''; return; }
      if (ev.target.closest('[data-rv-del]')) {
        if (!mine || !confirm('내 리뷰를 지울까요? 되돌릴 수 없어요.')) return;
        window.QB.rpc('delete_my_review', { p_id: mine.id }).then(function () { toast('지웠어요'); load(); }).catch(function (e) { toast(errMsg(e)); });
        return;
      }
      var rep = ev.target.closest('[data-report]');
      if (rep) {
        var S = window.QB && window.QB.state();
        if (!S || !S.user) { toast('로그인하면 신고할 수 있어요'); return; }
        var why = prompt('신고 이유를 적어 주세요 (광고, 비방, 다른 글 복사, 책과 무관 등)');
        if (!why) return;
        window.QB.rpc('report_review', { p_id: rep.getAttribute('data-report'), p_reason: why }).then(function () { toast('신고를 받았어요. 운영자가 확인할게요'); }).catch(function (e) { toast(errMsg(e)); });
      }
    });
    load();
  }

  // ───────── 홈: 새 리뷰 ─────────
  var recent = $('#recent-reviews');
  if (recent) {
    qbReady().then(function (qb) {
      if (!qb) return;
      return qb.rpc('recent_reviews', { p_limit: 6 }).then(function (rows) {
        if (!rows.length) return;
        $('.rv-grid', recent).innerHTML = rows.map(function (r) { return reviewCard(r, { withBook: true }); }).join('');
        recent.hidden = false;
      });
    }).catch(function (e) { console.error(e); });
  }

  // ───────── 내 정보: 내 리뷰 ─────────
  var meBox = $('#me-reviews');
  if (meBox) {
    qbReady().then(function (qb) {
      if (!qb || !qb.state().user) return;
      return qb.rpc('my_reviews').then(function (rows) {
        meBox.innerHTML = rows.length ? rows.map(function (r) {
          var st = STATUS[r.status] || [r.status, ''];
          return '<li><a href="' + bookUrl(r.isbn13) + '#reviews">' + esc(r.book && r.book.title || r.isbn13) + '</a> <span class="badge st-' + esc(r.status) + '">' + esc(st[0]) + '</span><br><span class="muted">' + esc(r.oneliner) + '</span>' + (r.mod_note ? '<br><small>운영자: ' + esc(r.mod_note) + '</small>' : '') + '</li>';
        }).join('') : '<li class="muted">아직 쓴 리뷰가 없어요. 읽은 책 페이지에서 한 줄평부터 남겨 보세요.</li>';
      });
    }).catch(function (e) { meBox.innerHTML = '<li class="muted">' + esc(errMsg(e)) + '</li>'; });
  }

  // ───────── 운영자: 리뷰 검수 ─────────
  var adm = $('#adm-reviews');
  if (adm) {
    var filt = $('#adm-rv-filter'), out = $('#adm-rv-list');
    function loadAdm() {
      window.QB.rpc('admin_reviews', { p_filter: filt.value }).then(function (rows) {
        $('#adm-rv-count').textContent = rows.length + '편';
        out.innerHTML = rows.map(function (r) {
          var st = STATUS[r.status] || [r.status];
          var reps = (r.reports || []).map(function (x) { return '<li>' + esc(x.reason) + ' <small class="muted">' + day(x.at) + '</small></li>'; }).join('');
          return '<div class="adm-row">' + reviewCard(Object.assign({}, r, { published_at: r.published_at || r.created_at }), { withBook: true }) +
            '<div class="adm-who">상태 <b>' + esc(st[0]) + '</b> · 이 작성자 리뷰 ' + r.author_reviews + '편(공개 ' + r.author_published + ') · 쓴 날 ' + day(r.created_at) +
            (reps ? '<ul class="small">신고 ' + reps + '</ul>' : '') + '</div>' +
            '<form class="adm-form" data-rv="' + esc(r.id) + '"><input name="note" placeholder="메모(작성자에게 보임)" value="' + esc(r.mod_note || '') + '">' +
            '<button class="btn small primary" value="published">공개</button><button class="btn small" value="hidden">숨김</button><button class="btn small ghost" value="rejected">반려</button></form></div>';
        }).join('') || '<p class="muted">해당하는 리뷰가 없어요</p>';
      }).catch(function (e) { toast(errMsg(e)); });
    }
    qbReady().then(function (qb) {
      if (!qb || !qb.state().admin) return;
      adm.hidden = false;
      filt.addEventListener('change', loadAdm);
      out.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var f = ev.target, to = ev.submitter ? ev.submitter.value : 'published';
        window.QB.rpc('admin_set_review', { p_id: f.getAttribute('data-rv'), p_status: to, p_note: f.note.value || null })
          .then(function () { toast('저장했어요'); loadAdm(); }).catch(function (e) { toast(errMsg(e)); });
      });
      loadAdm();
    });
  }
})();
