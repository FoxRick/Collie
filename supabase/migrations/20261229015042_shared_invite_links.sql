-- Session-only identities satisfy the existing composite FK without directory rights.
alter table public.collaboration_org_members drop constraint collaboration_org_members_status_check,
  add constraint collaboration_org_members_status_check check (status in ('active','revoked','session_only'));
alter policy collaboration_org_member_read on public.collaboration_org_members
  using (status='active' and collaboration_private.is_org_member(org_id,(select auth.uid())));

create or replace function collaboration_private.is_session_member(p_session_id uuid,p_user_id uuid)
returns boolean language sql stable security definer set search_path='' as $$
  select exists(select 1 from public.collaboration_session_members m
    join public.collaboration_org_members om using(org_id,user_id)
    where m.session_id=p_session_id and m.user_id=p_user_id and m.status='active'
      and om.status in ('active','session_only'))
$$;

-- Preserve the admission scope even for an existing directory member.
alter table public.collaboration_session_members add column joined_by_link boolean not null default false;

-- A new link replaces the previous one. Never store the bearer value.
create table collaboration_private.invite_links (
  session_id uuid primary key references public.collaboration_sessions on delete cascade,
  token_hash bytea unique not null,
  issuer uuid not null references auth.users,
  expires_at timestamptz not null,
  redeemed_by uuid references auth.users
);
alter table collaboration_private.invite_links enable row level security;
revoke all on collaboration_private.invite_links from public,anon,authenticated,service_role;

create function collaboration_private.command_with_links(p_command text,p_payload jsonb)
returns jsonb language plpgsql security definer set search_path='' as $$
declare
  actor uuid := auth.uid();
  room public.collaboration_sessions%rowtype;
  link collaboration_private.invite_links%rowtype;
  cfg public.collaboration_config%rowtype;
  token text := p_payload->>'token';
  target uuid;
  participants integer;
  snapshot jsonb;
  invitation public.collaboration_org_invites%rowtype;
  managing boolean := p_command in ('create_link','revoke_link');
begin
  if actor is null then perform collaboration_private.fail('UNAUTHENTICATED'); end if;
  if p_command is null or jsonb_typeof(p_payload) is distinct from 'object' then perform collaboration_private.fail('INVALID_PAYLOAD'); end if;
  -- A link creates a scoped membership. Only an explicit, matching organization
  -- invitation can promote it, including when the two joins race.
  if p_command='accept_organization_invite' then
    select * into invitation from public.collaboration_org_invites
      where invite_id=(p_payload->>'invite_id')::uuid and invited_user_id=actor
        and status='pending' for update;
    if not found then perform collaboration_private.fail('NOT_FOUND'); end if;
    if not collaboration_private.rollout_enabled(actor,invitation.org_id)
      then perform collaboration_private.fail('ROLLOUT_DISABLED'); end if;
    select * into strict cfg from public.collaboration_config where singleton for share;
    if not cfg.shared_text_enabled then perform collaboration_private.fail('FEATURE_DISABLED'); end if;
    insert into public.collaboration_org_members as member(org_id,user_id,display_name,role)
      values(invitation.org_id,actor,invitation.display_name,'member')
      on conflict(org_id,user_id) do update set status='active',
        display_name=excluded.display_name,revision=member.revision+1,joined_at=now()
      where member.status='session_only';
    if not found then perform collaboration_private.fail('FORBIDDEN'); end if;
    update public.collaboration_org_invites set status='accepted',accepted_at=now()
      where invite_id=invitation.invite_id;
    return jsonb_build_object('ok',true,'org_id',invitation.org_id);
  end if;
  if p_command='bootstrap' then
    snapshot := collaboration_private.command_with_rollout(actor,p_command,p_payload);
    return jsonb_set(snapshot,'{sessions}',coalesce((
      select jsonb_agg(item || jsonb_build_object(
        'joined_by_link',exists(select 1 from public.collaboration_session_members m
          where m.session_id=(item->>'session_id')::uuid and m.user_id=actor and m.joined_by_link),
        'has_link_members',exists(select 1 from public.collaboration_session_members m
          where m.session_id=(item->>'session_id')::uuid and m.status='active' and m.joined_by_link)))
      from jsonb_array_elements(snapshot->'sessions') item),'[]'::jsonb));
  end if;
  if p_command='request_archive' and exists(select 1 from public.collaboration_session_members
    where session_id=(p_payload->>'session_id')::uuid and user_id=actor and joined_by_link)
  then perform collaboration_private.fail('FORBIDDEN'); end if;
  if p_command='continue_session' then
    -- The legacy continuation copies every member, which exceeds a link's scope.
    target := (p_payload->>'session_id')::uuid;
    perform 1 from public.collaboration_sessions where session_id=target for update;
    if not collaboration_private.is_session_member(target,actor) or exists(
      select 1 from public.collaboration_session_members m
      where m.session_id=target and m.status='active' and m.joined_by_link)
    then perform collaboration_private.fail('FORBIDDEN'); end if;
  end if;
  if p_command not in ('create_link','revoke_link','preview_link','join_link') then
    return collaboration_private.command_with_rollout(actor,p_command,p_payload);
  end if;
  if not exists(select 1 from auth.users u where u.id=actor and u.email_confirmed_at is not null
    and u.is_anonymous is false) then perform collaboration_private.fail('VERIFIED_ACCOUNT_REQUIRED'); end if;
  if managing then
    target := (p_payload->>'session_id')::uuid;
  else
    if token is null or token !~ '^[0-9a-f]{64}$' then perform collaboration_private.fail('LINK_UNAVAILABLE'); end if;
    select session_id into target from collaboration_private.invite_links
      where token_hash=sha256(convert_to(token,'UTF8'));
  end if;

  -- All changes use the same lock order as membership and quota admission.
  select * into strict cfg from public.collaboration_config where singleton for share;
  select * into room from public.collaboration_sessions where session_id=target for update;
  if not found then perform collaboration_private.fail('LINK_UNAVAILABLE'); end if;
  if managing then
    if not collaboration_private.is_session_member(target,actor) or not exists(
      select 1 from public.collaboration_session_members where session_id=target and user_id=actor and role='owner')
    then perform collaboration_private.fail('FORBIDDEN'); end if;
    if p_command='revoke_link' then
      delete from collaboration_private.invite_links where session_id=target;
      return jsonb_build_object('ok',true);
    end if;
  else
    select * into link from collaboration_private.invite_links
      where session_id=target and token_hash=sha256(convert_to(token,'UTF8'));
    if not found or link.expires_at<=clock_timestamp() or
      (link.redeemed_by is not null and link.redeemed_by<>actor) or
      not collaboration_private.is_session_member(target,link.issuer)
    then perform collaboration_private.fail('LINK_UNAVAILABLE'); end if;
  end if;
  if not cfg.shared_text_enabled or not collaboration_private.rollout_enabled(actor,room.org_id)
    or (not managing and not collaboration_private.rollout_enabled(link.issuer,room.org_id))
  then perform collaboration_private.fail('ROLLOUT_DISABLED'); end if;
  -- Slack conversations have a separate external audience and retention policy.
  if exists(select 1 from public.collaboration_slack_threads where session_id=target)
  then perform collaboration_private.fail('EXTERNAL_AUDIENCE'); end if;
  if room.status<>'active' then perform collaboration_private.fail('LINK_UNAVAILABLE'); end if;
  if not managing and collaboration_private.is_session_member(target,actor) then
    return jsonb_build_object('session_id',target,'already_joined',true);
  end if;
  if not managing and (link.redeemed_by is not null or exists(
      select 1 from public.collaboration_session_members where session_id=target and user_id=actor)
    or exists(select 1 from public.collaboration_org_members where org_id=room.org_id and user_id=actor and status='revoked'))
  then perform collaboration_private.fail('LINK_UNAVAILABLE'); end if;
  select count(*) into participants from public.collaboration_session_members
    where session_id=target and status in ('active','invited');
  if participants>=cfg.max_participants then perform collaboration_private.fail('QUOTA_EXCEEDED'); end if;
  if exists(select 1 from public.collaboration_session_members m where m.session_id=target and m.status='active'
    and not exists(select 1 from public.collaboration_session_audience_consents c
      where c.session_id=target and c.user_id=m.user_id and c.policy_version=1))
  then perform collaboration_private.fail('AUDIENCE_CONSENT_REQUIRED'); end if;
  if p_command='preview_link' then
    return jsonb_build_object('session_id',target,'participants',participants,'expires_at',link.expires_at,
      'membership_revision',room.membership_revision,'audience_policy_version',1);
  end if;
  if p_payload->'audience_consent' is distinct from 'true'::jsonb
    or p_payload->'audience_policy_version' is distinct from '1'::jsonb
    or p_payload->'membership_revision' is distinct from to_jsonb(room.membership_revision)
  then perform collaboration_private.fail('AUDIENCE_CONSENT_REQUIRED'); end if;
  if p_command='create_link' then
    token := replace(gen_random_uuid()::text || gen_random_uuid()::text,'-','');
    insert into collaboration_private.invite_links(session_id,token_hash,issuer,expires_at)
      values(target,sha256(convert_to(token,'UTF8')),actor,clock_timestamp()+interval '24 hours')
      on conflict(session_id) do update set token_hash=excluded.token_hash, issuer=excluded.issuer,
        expires_at=excluded.expires_at, redeemed_by=null returning * into link;
    return jsonb_build_object('token',token,'expires_at',link.expires_at);
  end if;

  insert into public.collaboration_org_members(org_id,user_id,display_name,role,status)
    values(room.org_id,actor,'Participant '||left(gen_random_uuid()::text,6),'member','session_only')
    on conflict do nothing;
  perform 1 from public.collaboration_org_members where org_id=room.org_id and user_id=actor
    and status in ('active','session_only') for share;
  if not found then perform collaboration_private.fail('FORBIDDEN'); end if;
  insert into public.collaboration_session_members(org_id,session_id,user_id,role,status,joined_at,joined_by_link)
    values(room.org_id,target,actor,'member','active',now(),true);
  insert into public.collaboration_session_audience_consents(session_id,user_id,policy_version)
    values(target,actor,1);
  update public.collaboration_sessions set revision=revision+1,membership_revision=membership_revision+1
    where session_id=target;
  update collaboration_private.invite_links set redeemed_by=actor where session_id=target;
  return jsonb_build_object('session_id',target,'already_joined',false);
end $$;
revoke all on function collaboration_private.command_with_links(text,jsonb) from public,anon,service_role;
grant execute on function collaboration_private.command_with_links(text,jsonb) to authenticated;
revoke execute on function collaboration_private.command_with_rollout(uuid,text,jsonb) from authenticated;
create or replace function public.collaboration_command(p_command text,p_payload jsonb)
returns jsonb language sql security invoker set search_path='' as $$
  select collaboration_private.command_with_links(p_command,p_payload)
$$;

-- Keep the existing archive protocol, including link members in both the frozen
-- manifest and the receipt ledger so their offline devices still block purge.
create or replace function collaboration_private.prepare_archive(p_session uuid)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  s public.collaboration_sessions%rowtype;
  cfg public.collaboration_config%rowtype;
  v_rev bigint;
  v_text text;
  v_digest text;
  v_bytes bigint;
  v_event_count bigint;
  v_max_seq bigint;
begin
  select * into s from public.collaboration_sessions where session_id = p_session for update;
  if not found or s.status <> 'closing' then perform collaboration_private.fail('INVALID_STATE'); end if;
  select * into cfg from public.collaboration_config where singleton for share;
  if exists (select 1 from public.collaboration_runs where session_id = p_session and status in ('queued','leased','needs_reconciliation'))
     or exists (select 1 from public.collaboration_quota_reservations where session_id = p_session and status = 'active')
     or exists (select 1 from public.collaboration_outbox where session_id = p_session and status in ('pending','claimed','failed','uncertain','manual_review'))
  then perform collaboration_private.fail('ARCHIVE_WORK_ACTIVE'); end if;

  -- Closing stops new admissions, but already accepted work may still publish.
  -- Freeze only here, after all such work has settled, at the authoritative
  -- canonical high-water mark.
  s.final_seq := s.next_seq - 1;
  select count(*), coalesce(max(seq), 0) into v_event_count, v_max_seq
  from public.collaboration_events where session_id = p_session;
  if v_event_count <> s.final_seq or v_max_seq <> s.final_seq
  then perform collaboration_private.fail('ARCHIVE_HISTORY_INCOMPLETE'); end if;
  update public.collaboration_sessions
  set final_seq = s.final_seq, revision = revision + 1
  where session_id = p_session;
  v_rev := s.membership_revision;
  v_text := jsonb_build_object(
    'version', 1, 'session_id', s.session_id, 'org_id', s.org_id,
    'final_seq', s.final_seq, 'final_sequence', s.final_seq,
    'membership_revision', s.membership_revision,
    'events', coalesce((select jsonb_agg(jsonb_build_object(
      'event_id', e.event_id, 'session_id', e.session_id, 'seq', e.seq,
      'kind', e.kind, 'message_id', e.message_id, 'author_id', e.author_id,
      'role', e.role, 'content', e.content, 'revision', e.revision,
      'created_at', e.created_at) order by e.seq)
      from public.collaboration_events e
      where e.session_id = p_session and e.seq <= s.final_seq), '[]'::jsonb),
    'files', coalesce((select jsonb_agg(jsonb_build_object(
      'id', f.file_id, 'bucket', 'collaboration-files', 'path', f.object_path,
      'sha256', f.sha256, 'byte_length', f.expected_bytes) order by f.file_id)
      from public.collaboration_file_reservations f
      where f.session_id = p_session and f.status = 'uploaded'), '[]'::jsonb),
    'recipients', coalesce((select jsonb_agg(jsonb_build_object('user_id', sm.user_id) order by sm.user_id)
      from public.collaboration_session_members sm
      join public.collaboration_org_members om on om.org_id = sm.org_id and om.user_id = sm.user_id
      where sm.session_id = p_session and sm.status = 'active' and om.status in ('active','session_only')), '[]'::jsonb)
  )::text;
  v_bytes := octet_length(convert_to(v_text, 'UTF8'));
  v_digest := encode(extensions.digest(convert_to(v_text, 'UTF8'), 'sha256'), 'hex');

  -- Archive completion may consume the already reserved admission headroom.
  -- A physical-capacity measurement is still required before duplicating data.
  if not coalesce((select
      measured_at > now() - interval '36 hours'
      and database_bytes + cfg.admission_reserve_bytes < cfg.project_physical_stop_bytes
    from public.collaboration_capacity_measurements
    order by measured_at desc limit 1), false)
  then perform collaboration_private.fail('CAPACITY_UNMEASURED'); end if;

  insert into public.collaboration_archive_manifests(
    session_id, archive_revision, membership_revision, final_seq,
    manifest_json, digest, byte_length, status)
  values (p_session, v_rev, v_rev, s.final_seq, v_text, v_digest, v_bytes, 'pending');
  insert into public.collaboration_archive_recipients(
    session_id, archive_revision, user_id, eligible, receipt_required, membership_revision)
  select p_session, v_rev, sm.user_id, true, true, v_rev
  from public.collaboration_session_members sm
  join public.collaboration_org_members om on om.org_id = sm.org_id and om.user_id = sm.user_id
  where sm.session_id = p_session and sm.status = 'active' and om.status in ('active','session_only');

  -- The initial command migration charged conservative canonical-manifest
  -- headroom with each event before accepting it. Record the exact manifest
  -- size without charging the duplicated payload a second time.
  update public.collaboration_sessions
  set status = 'archive_pending', archive_manifest_bytes = v_bytes
  where session_id = p_session;
  return jsonb_build_object('session_id', p_session, 'archive_revision', v_rev,
    'manifest_digest', v_digest, 'byte_length', v_bytes, 'final_seq', s.final_seq);
end $$;
revoke all on function collaboration_private.prepare_archive(uuid) from public, anon, authenticated, service_role;
