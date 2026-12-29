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
  managing boolean := p_command in ('create_link','revoke_link');
begin
  if actor is null then perform collaboration_private.fail('UNAUTHENTICATED'); end if;
  if jsonb_typeof(p_payload) is distinct from 'object' then perform collaboration_private.fail('INVALID_PAYLOAD'); end if;
  if p_command='continue_session' then
    -- The legacy continuation copies every member, which exceeds a link's scope.
    target := (p_payload->>'session_id')::uuid;
    if not collaboration_private.is_session_member(target,actor) or exists(
      select 1 from public.collaboration_session_members m join public.collaboration_org_members o using(org_id,user_id)
      where m.session_id=target and m.status='active' and o.status='session_only')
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
  insert into public.collaboration_session_members(org_id,session_id,user_id,role,status,joined_at)
    values(room.org_id,target,actor,'member','active',now());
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
