-- =====================================================================
-- C.books 독자 리뷰 — schema.sql 다음에 실행 (여러 번 실행해도 안전)
--
--   reviews         회원이 쓴 리뷰 (책 1권당 1인 1편, 수정 가능)
--   review_reports  신고
--
-- 공개: 처음 쓰는 사람은 운영자 승인 후 공개, 승인된 리뷰가 3편 이상이면 바로 공개.
-- 표 직접 읽기·쓰기는 막고(RLS), 공개 리뷰는 함수(book_reviews·recent_reviews)로만 읽는다.
-- 그래서 작성자 계정 id·이메일·실명은 밖으로 나가지 않고, 필명만 보인다.
-- 태그 목록은 data/site.json reviewTags 와 같아야 한다.
-- =====================================================================

create table if not exists reviews (
  id            uuid primary key default gen_random_uuid(),
  isbn13        text not null,
  user_id       uuid not null references auth.users on delete cascade,   -- 탈퇴하면 리뷰도 삭제
  pen_name      text not null check (char_length(pen_name) between 1 and 20),
  oneliner      text not null check (char_length(oneliner) between 5 and 140),
  title         text check (title is null or char_length(title) <= 80),
  body          text check (body is null or char_length(body) <= 20000),
  tags          text[] not null default '{}',
  received_copy boolean not null default false,      -- 출판사·저자에게 책을 받았음 (표시 의무)
  status        text not null default 'pending' check (status in ('pending','published','hidden','rejected')),
  mod_note      text,                                 -- 운영자 메모 (작성자에게 보임)
  created_at    timestamptz default now(),
  updated_at    timestamptz default now(),
  published_at  timestamptz,
  unique (isbn13, user_id)
);
create index if not exists reviews_book on reviews(isbn13, status, published_at desc);
create index if not exists reviews_recent on reviews(status, published_at desc);
create index if not exists reviews_user on reviews(user_id, created_at desc);

create table if not exists review_reports (
  id         bigint generated always as identity primary key,
  review_id  uuid not null references reviews on delete cascade,
  user_id    uuid references auth.users on delete set null,
  reason     text not null check (char_length(reason) between 1 and 300),
  resolved   boolean not null default false,
  created_at timestamptz default now(),
  unique (review_id, user_id)
);

alter table reviews        enable row level security;
alter table review_reports enable row level security;

drop policy if exists "본인 리뷰 읽기" on reviews;
create policy "본인 리뷰 읽기" on reviews for select using (user_id = auth.uid() or is_admin());
drop policy if exists "운영자 신고 읽기" on review_reports;
create policy "운영자 신고 읽기" on review_reports for select using (is_admin());

-- ── 도우미 ──────────────────────────────────────────────────────────
create or replace function review_tag_list() returns text[] language sql immutable as $$
  select array['새신자','청년','소그룹 교재','목회자','신학생','부모','위로가 필요한 분','사회와 신앙','깊이 읽기','함께 읽기']
$$;

create or replace function is_member() returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from profiles where id = auth.uid() and signup_completed_at is not null and withdrawn_at is null)
$$;

-- 공개용 모양: 작성자 계정 정보 없이
create or replace function review_public(r reviews) returns jsonb language sql stable as $$
  select jsonb_build_object('id', r.id, 'isbn13', r.isbn13, 'pen_name', r.pen_name, 'oneliner', r.oneliner,
    'title', r.title, 'body', r.body, 'tags', to_jsonb(r.tags), 'received_copy', r.received_copy,
    'published_at', r.published_at, 'edited', r.updated_at > r.published_at + interval '1 minute')
$$;

-- 책 제목·표지 (books 표 = 판매 도서. 없으면 null → 화면에서 isbn 으로 대체)
create or replace function review_book(p_isbn text) returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object('title', b.title, 'cover', b.cover) from books b where b.isbn13 = p_isbn
$$;

-- ── 읽기 ────────────────────────────────────────────────────────────
-- 책 한 권의 공개 리뷰 + (로그인했다면) 내 리뷰
create or replace function book_reviews(p_isbn text) returns jsonb
language sql stable security definer set search_path = public as $$
  select jsonb_build_object(
    'reviews', coalesce((select jsonb_agg(review_public(r) order by r.published_at desc)
                           from reviews r where r.isbn13 = p_isbn and r.status = 'published'), '[]'::jsonb),
    'mine', (select to_jsonb(r) - 'user_id' from reviews r where r.isbn13 = p_isbn and r.user_id = auth.uid()))
$$;

-- 최근 공개 리뷰 (홈·빌드용)
create or replace function recent_reviews(p_limit int default 12) returns jsonb
language sql stable security definer set search_path = public as $$
  select coalesce(jsonb_agg(x.j order by x.published_at desc), '[]'::jsonb) from (
    select review_public(r) || jsonb_build_object('book', review_book(r.isbn13)) as j, r.published_at from reviews r where r.status = 'published'
    order by r.published_at desc limit least(greatest(p_limit, 1), 500)) x
$$;

-- 내 리뷰 전체 (내 정보 화면)
create or replace function my_reviews() returns jsonb
language sql stable security definer set search_path = public as $$
  select coalesce(jsonb_agg((to_jsonb(r) - 'user_id') || jsonb_build_object('book', review_book(r.isbn13)) order by r.created_at desc), '[]'::jsonb)
    from reviews r where r.user_id = auth.uid()
$$;

-- ── 쓰기 ────────────────────────────────────────────────────────────
-- 쓰기·고치기 (책 1권당 1편). 반환: 저장된 리뷰
create or replace function submit_review(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare uid uuid := auth.uid(); trusted boolean; tg text[]; t text; r reviews; recent int;
  v_isbn text := trim(coalesce(p->>'isbn13', ''));
  v_pen  text := trim(coalesce(p->>'pen_name', ''));
  v_one  text := trim(coalesce(p->>'oneliner', ''));
  v_ttl  text := nullif(trim(coalesce(p->>'title', '')), '');
  v_body text := nullif(trim(coalesce(p->>'body', '')), '');
begin
  if uid is null then raise exception '로그인이 필요해요'; end if;
  if not is_member() then raise exception '가입을 마친 회원만 리뷰를 쓸 수 있어요'; end if;
  if v_isbn !~ '^[0-9A-Za-z-]{5,40}$' then raise exception '책 정보가 올바르지 않아요'; end if;
  if char_length(v_pen) not between 1 and 20 then raise exception '필명은 1~20자로 적어 주세요'; end if;
  if char_length(v_one) not between 5 and 140 then raise exception '한 줄평은 5~140자로 적어 주세요'; end if;
  if v_body is not null and char_length(v_body) < 50 then raise exception '긴 리뷰는 50자 이상 적어 주세요 (짧으면 한 줄평만 남겨도 돼요)'; end if;
  select coalesce(array_agg(distinct x), '{}') into tg from jsonb_array_elements_text(coalesce(p->'tags', '[]'::jsonb)) x;
  if cardinality(tg) > 3 then raise exception '태그는 3개까지 고를 수 있어요'; end if;
  foreach t in array tg loop
    if not (t = any(review_tag_list())) then raise exception '알 수 없는 태그: %', t; end if;
  end loop;
  -- 하루 20편 제한 (스팸 방지)
  select count(*) into recent from reviews where user_id = uid and updated_at > now() - interval '1 day';
  if recent >= 20 then raise exception '오늘은 더 쓸 수 없어요. 내일 다시 써 주세요'; end if;

  trusted := (select count(*) from reviews where user_id = uid and status = 'published' and isbn13 <> v_isbn) >= 3;

  insert into reviews as rv (isbn13, user_id, pen_name, oneliner, title, body, tags, received_copy, status, published_at)
  values (v_isbn, uid, v_pen, v_one, v_ttl, v_body, tg, coalesce((p->>'received_copy')::boolean, false),
          case when trusted then 'published' else 'pending' end, case when trusted then now() end)
  on conflict (isbn13, user_id) do update set
    pen_name = excluded.pen_name, oneliner = excluded.oneliner, title = excluded.title, body = excluded.body,
    tags = excluded.tags, received_copy = excluded.received_copy, updated_at = now(),
    -- 숨김·반려된 글은 고쳐도 다시 검수. 신뢰 작성자는 바로 공개, 아니면 공개 글을 고치면 다시 검수
    status = case when rv.status in ('hidden') then 'hidden'
                  when trusted then 'published' else 'pending' end,
    published_at = case when trusted then coalesce(rv.published_at, now()) else rv.published_at end
  returning * into r;
  return to_jsonb(r) - 'user_id';
end $$;

create or replace function delete_my_review(p_id uuid) returns void
language plpgsql security definer set search_path = public as $$
begin
  delete from reviews where id = p_id and user_id = auth.uid();
  if not found then raise exception '지울 리뷰를 찾지 못했어요'; end if;
end $$;

create or replace function report_review(p_id uuid, p_reason text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception '로그인하면 신고할 수 있어요'; end if;
  if char_length(trim(coalesce(p_reason, ''))) not between 1 and 300 then raise exception '신고 이유를 적어 주세요'; end if;
  if not exists (select 1 from reviews where id = p_id and status = 'published') then raise exception '리뷰를 찾지 못했어요'; end if;
  insert into review_reports (review_id, user_id, reason) values (p_id, auth.uid(), trim(p_reason))
  on conflict (review_id, user_id) do update set reason = excluded.reason, resolved = false, created_at = now();
end $$;

-- ── 운영자 ──────────────────────────────────────────────────────────
-- 검수 목록: pending / reported / published / hidden / rejected
create or replace function admin_reviews(p_filter text default 'pending') returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if not is_admin() then raise exception '운영자만'; end if;
  return coalesce((
    select jsonb_agg(j order by (j->>'created_at') desc) from (
      select to_jsonb(r) - 'user_id' || jsonb_build_object(
               'book', review_book(r.isbn13),
               'author_reviews', (select count(*) from reviews x where x.user_id = r.user_id),
               'author_published', (select count(*) from reviews x where x.user_id = r.user_id and x.status = 'published'),
               'reports', (select coalesce(jsonb_agg(jsonb_build_object('reason', rr.reason, 'at', rr.created_at)), '[]'::jsonb)
                             from review_reports rr where rr.review_id = r.id and not rr.resolved)) as j
        from reviews r
       where case when p_filter = 'reported' then exists (select 1 from review_reports rr where rr.review_id = r.id and not rr.resolved)
                  else r.status = p_filter end
       order by r.created_at desc limit 300) s), '[]'::jsonb);
end $$;

create or replace function admin_set_review(p_id uuid, p_status text, p_note text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not is_admin() then raise exception '운영자만'; end if;
  if p_status not in ('pending','published','hidden','rejected') then raise exception '상태 값 오류'; end if;
  update reviews set status = p_status, mod_note = nullif(trim(coalesce(p_note, '')), ''),
         published_at = case when p_status = 'published' then coalesce(published_at, now()) else published_at end
   where id = p_id;
  update review_reports set resolved = true where review_id = p_id;
end $$;

-- ── 실행 권한 ───────────────────────────────────────────────────────
revoke all on function review_public(reviews) from public;
revoke all on function review_book(text) from public;
grant execute on function book_reviews(text), recent_reviews(int) to anon, authenticated;
grant execute on function my_reviews(), submit_review(jsonb), delete_my_review(uuid), report_review(uuid, text),
      admin_reviews(text), admin_set_review(uuid, text, text), is_member() to authenticated;
