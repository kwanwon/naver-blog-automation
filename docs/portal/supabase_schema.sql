-- ============================================================
-- 라이온 블로그 자동화 - 모바일 웹 포털 전용 Supabase 스키마
-- ⚠️ 반드시 체육관 관리 프로그램과 완전히 분리된 "새 Supabase 프로젝트"에서 실행하세요.
-- ============================================================

create extension if not exists pgcrypto;

-- 1. PC 단말기 상태 테이블 (외부 직접 SELECT/UPDATE 차단, RPC로만 접근)
create table if not exists public.portal_devices (
    serial_number text primary key,
    portal_token text not null,
    gym_name text not null default '',
    status_json jsonb not null default '{}'::jsonb,
    last_seen_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- 2. 원격 명령 큐 테이블
create table if not exists public.portal_commands (
    id uuid primary key default gen_random_uuid(),
    serial_number text not null references public.portal_devices(serial_number) on delete cascade,
    command_type text not null,
    payload jsonb not null default '{}'::jsonb,
    status text not null default 'pending',
    result_message text not null default '',
    created_at timestamptz not null default now(),
    started_at timestamptz,
    completed_at timestamptz
);

create index if not exists idx_portal_commands_serial_status_created
    on public.portal_commands (serial_number, status, created_at);

create index if not exists idx_portal_commands_serial_created_desc
    on public.portal_commands (serial_number, created_at desc);

-- 테이블 직접 접근 차단 (RLS 활성화, 정책 미부여 -> SECURITY DEFINER RPC만 허용)
alter table public.portal_devices enable row level security;
alter table public.portal_commands enable row level security;

-- ============================================================
-- 3. RPC 함수 (시리얼 + 1회성 기기 토큰 검증)
-- ============================================================

-- (1) PC 앱 시작/QR 생성 시 단말기 등록 또는 토큰 갱신
create or replace function public.portal_register_device(
    p_serial text,
    p_token text,
    p_gym_name text default '',
    p_status_json jsonb default '{}'::jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
begin
    if coalesce(trim(p_serial), '') = '' or length(coalesce(trim(p_token), '')) < 12 then
        return jsonb_build_object('ok', false, 'error', 'invalid_params');
    end if;

    insert into public.portal_devices (serial_number, portal_token, gym_name, status_json, last_seen_at, updated_at)
    values (trim(p_serial), trim(p_token), coalesce(p_gym_name, ''), coalesce(p_status_json, '{}'::jsonb), now(), now())
    on conflict (serial_number) do update set
        portal_token = excluded.portal_token,
        gym_name = excluded.gym_name,
        status_json = excluded.status_json,
        last_seen_at = now(),
        updated_at = now();

    return jsonb_build_object('ok', true);
end;
$$;

-- (2) PC 백그라운드 폴링: 상태 하트비트 저장 + 대기 중인 명령 1건 원자적 수신
create or replace function public.portal_heartbeat_and_poll(
    p_serial text,
    p_token text,
    p_status_json jsonb default '{}'::jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_device public.portal_devices%rowtype;
    v_cmd public.portal_commands%rowtype;
begin
    select * into v_device
    from public.portal_devices
    where serial_number = trim(coalesce(p_serial, ''))
      and portal_token = trim(coalesce(p_token, ''));

    if not found then
        return jsonb_build_object('ok', false, 'error', 'unauthorized_device');
    end if;

    update public.portal_devices
    set status_json = coalesce(p_status_json, '{}'::jsonb),
        gym_name = coalesce(nullif(p_status_json->>'gym_name', ''), gym_name),
        last_seen_at = now(),
        updated_at = now()
    where serial_number = v_device.serial_number;

    -- 가장 오래된 pending 명령 1개만 atomic claim
    select * into v_cmd
    from public.portal_commands
    where serial_number = v_device.serial_number
      and status = 'pending'
    order by created_at asc
    limit 1
    for update skip locked;

    if found then
        update public.portal_commands
        set status = 'running',
            started_at = now()
        where id = v_cmd.id
        returning * into v_cmd;

        return jsonb_build_object(
            'ok', true,
            'command', jsonb_build_object(
                'id', v_cmd.id,
                'command_type', v_cmd.command_type,
                'payload', v_cmd.payload,
                'created_at', v_cmd.created_at
            )
        );
    end if;

    return jsonb_build_object('ok', true, 'command', null);
end;
$$;

-- (3) PC 실행 결과 보고
create or replace function public.portal_complete_command(
    p_serial text,
    p_token text,
    p_cmd_id uuid,
    p_status text,
    p_result_message text default ''
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_valid boolean;
begin
    select exists(
        select 1 from public.portal_devices
        where serial_number = trim(coalesce(p_serial, ''))
          and portal_token = trim(coalesce(p_token, ''))
    ) into v_valid;

    if not v_valid then
        return jsonb_build_object('ok', false, 'error', 'unauthorized_device');
    end if;

    update public.portal_commands
    set status = case when p_status in ('done', 'failed') then p_status else 'done' end,
        result_message = coalesce(p_result_message, ''),
        completed_at = now()
    where id = p_cmd_id
      and serial_number = trim(p_serial);

    return jsonb_build_object('ok', true);
end;
$$;

-- (4) 스마트폰 상태 조회 (PC 온라인 여부 + 최근 명령 12건)
create or replace function public.portal_get_status(
    p_serial text,
    p_token text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_device public.portal_devices%rowtype;
    v_cmds jsonb;
    v_online boolean;
begin
    select * into v_device
    from public.portal_devices
    where serial_number = trim(coalesce(p_serial, ''))
      and portal_token = trim(coalesce(p_token, ''));

    if not found then
        return jsonb_build_object('ok', false, 'error', 'invalid_token');
    end if;

    v_online := (now() - v_device.last_seen_at) < interval '25 seconds';

    select coalesce(jsonb_agg(sub.row_obj), '[]'::jsonb) into v_cmds
    from (
        select jsonb_build_object(
            'id', c.id,
            'command_type', c.command_type,
            'payload', c.payload,
            'status', c.status,
            'result_message', c.result_message,
            'created_at', c.created_at,
            'completed_at', c.completed_at
        ) as row_obj
        from public.portal_commands c
        where c.serial_number = v_device.serial_number
        order by c.created_at desc
        limit 12
    ) sub;

    return jsonb_build_object(
        'ok', true,
        'online', v_online,
        'gym_name', v_device.gym_name,
        'last_seen_at', v_device.last_seen_at,
        'status_json', v_device.status_json,
        'recent_commands', v_cmds
    );
end;
$$;

-- (5) 스마트폰 원격 명령 등록
create or replace function public.portal_create_command(
    p_serial text,
    p_token text,
    p_command_type text,
    p_payload jsonb default '{}'::jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_valid boolean;
    v_cmd_id uuid;
begin
    select exists(
        select 1 from public.portal_devices
        where serial_number = trim(coalesce(p_serial, ''))
          and portal_token = trim(coalesce(p_token, ''))
    ) into v_valid;

    if not v_valid then
        return jsonb_build_object('ok', false, 'error', 'invalid_token');
    end if;

    -- 라이브 DB 호환을 위해 확장 제어는 payload.action 경유를 우선 지원하며, 신규 스키마는 직접 command_type도 함께 허용
    if p_command_type not in (
        'start_scheduler', 'stop_scheduler', 'post_blog_now', 'instant_photo_post',
        'pause_scheduler', 'resume_scheduler', 'start_drive_watch', 'stop_drive_watch',
        'run_idle_activity', 'retry_pending', 'discard_pending'
    ) then
        return jsonb_build_object('ok', false, 'error', 'invalid_command_type');
    end if;

    insert into public.portal_commands (serial_number, command_type, payload, status)
    values (trim(p_serial), p_command_type, coalesce(p_payload, '{}'::jsonb), 'pending')
    returning id into v_cmd_id;

    return jsonb_build_object('ok', true, 'command_id', v_cmd_id);
end;
$$;

revoke all on function public.portal_register_device(text, text, text, jsonb) from public;
revoke all on function public.portal_heartbeat_and_poll(text, text, jsonb) from public;
revoke all on function public.portal_complete_command(text, text, uuid, text, text) from public;
revoke all on function public.portal_get_status(text, text) from public;
revoke all on function public.portal_create_command(text, text, text, jsonb) from public;

grant execute on function public.portal_register_device(text, text, text, jsonb) to anon, authenticated;
grant execute on function public.portal_heartbeat_and_poll(text, text, jsonb) to anon, authenticated;
grant execute on function public.portal_complete_command(text, text, uuid, text, text) to anon, authenticated;
grant execute on function public.portal_get_status(text, text) to anon, authenticated;
grant execute on function public.portal_create_command(text, text, text, jsonb) to anon, authenticated;

-- ============================================================
-- 4. 임시 사진 버킷 (PC 다운로드 즉시 삭제 -> 용량 0MB 유지)
--    경로 규칙: {serial_number}/{portal_token}/{job_id}/{index}.jpg
-- ============================================================

create or replace function public.portal_verify_storage_path(p_object_name text)
returns boolean
language sql
security definer
set search_path = public
as $$
    select exists (
        select 1
        from public.portal_devices d
        where d.serial_number = (storage.foldername(p_object_name))[1]
          and d.portal_token = (storage.foldername(p_object_name))[2]
    );
$$;

revoke all on function public.portal_verify_storage_path(text) from public;
grant execute on function public.portal_verify_storage_path(text) to anon, authenticated;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'portal-temp-photos',
    'portal-temp-photos',
    false,
    41943040,
    array['image/jpeg', 'image/png', 'image/webp', 'video/mp4', 'video/quicktime', 'video/webm']
)
on conflict (id) do update set
    public = false,
    file_size_limit = 41943040,
    allowed_mime_types = array['image/jpeg', 'image/png', 'image/webp', 'video/mp4', 'video/quicktime', 'video/webm'];

drop policy if exists "portal_temp_photos_insert" on storage.objects;
create policy "portal_temp_photos_insert"
on storage.objects for insert
to anon, authenticated
with check (
    bucket_id = 'portal-temp-photos'
    and public.portal_verify_storage_path(name)
);

drop policy if exists "portal_temp_photos_select" on storage.objects;
create policy "portal_temp_photos_select"
on storage.objects for select
to anon, authenticated
using (
    bucket_id = 'portal-temp-photos'
    and public.portal_verify_storage_path(name)
);

drop policy if exists "portal_temp_photos_update" on storage.objects;
create policy "portal_temp_photos_update"
on storage.objects for update
to anon, authenticated
using (
    bucket_id = 'portal-temp-photos'
    and public.portal_verify_storage_path(name)
)
with check (
    bucket_id = 'portal-temp-photos'
    and public.portal_verify_storage_path(name)
);

drop policy if exists "portal_temp_photos_delete" on storage.objects;
create policy "portal_temp_photos_delete"
on storage.objects for delete
to anon, authenticated
using (
    bucket_id = 'portal-temp-photos'
    and public.portal_verify_storage_path(name)
);


-- ============================================================
-- 5. 1PC 기기 바인딩 & 시리얼 기반 클라우드 설정 백업/이전
-- ============================================================

create table if not exists public.serial_device_bindings (
    serial_number text primary key,
    active_device_id text not null,
    active_device_label text not null default '',
    transfer_month text not null default to_char(now(), 'YYYY-MM'),
    transfers_used int not null default 0,
    max_monthly_transfers int not null default 3,
    encrypted_config_b64 text not null default '',
    app_version text not null default '',
    backup_updated_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

alter table public.serial_device_bindings enable row level security;

create or replace function public.serial_get_binding_status(
    p_serial text,
    p_device_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_serial text := upper(trim(coalesce(p_serial, '')));
    v_dev text := trim(coalesce(p_device_id, ''));
    v_row public.serial_device_bindings%rowtype;
    v_cur_month text := to_char(now(), 'YYYY-MM');
    v_used int := 0;
begin
    if v_serial = '' or v_dev = '' then
        return jsonb_build_object('ok', false, 'error', 'invalid_params');
    end if;

    select * into v_row
    from public.serial_device_bindings
    where serial_number = v_serial;

    if not found then
        return jsonb_build_object(
            'ok', true,
            'bound', false,
            'is_current_device', true,
            'device_label', '',
            'transfers_used', 0,
            'max_monthly_transfers', 3,
            'has_backup', false,
            'backup_updated_at', null
        );
    end if;

    v_used := case when v_row.transfer_month = v_cur_month then v_row.transfers_used else 0 end;

    return jsonb_build_object(
        'ok', true,
        'bound', true,
        'is_current_device', (v_row.active_device_id = v_dev),
        'device_label', v_row.active_device_label,
        'transfers_used', v_used,
        'max_monthly_transfers', v_row.max_monthly_transfers,
        'has_backup', (length(coalesce(v_row.encrypted_config_b64, '')) > 0),
        'backup_updated_at', v_row.backup_updated_at
    );
end;
$$;

create or replace function public.serial_claim_or_verify_device(
    p_serial text,
    p_device_id text,
    p_device_label text default '',
    p_force_transfer boolean default false
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_serial text := upper(trim(coalesce(p_serial, '')));
    v_dev text := trim(coalesce(p_device_id, ''));
    v_label text := left(trim(coalesce(p_device_label, '')), 120);
    v_cur_month text := to_char(now(), 'YYYY-MM');
    v_row public.serial_device_bindings%rowtype;
    v_used int := 0;
begin
    if v_serial = '' or v_dev = '' then
        return jsonb_build_object('ok', false, 'error', 'invalid_params');
    end if;

    select * into v_row
    from public.serial_device_bindings
    where serial_number = v_serial
    for update;

    if not found then
        insert into public.serial_device_bindings (
            serial_number, active_device_id, active_device_label, transfer_month, transfers_used
        ) values (
            v_serial, v_dev, v_label, v_cur_month, 0
        );
        return jsonb_build_object(
            'ok', true,
            'transferred', false,
            'transfers_used', 0,
            'max_monthly_transfers', 3
        );
    end if;

    v_used := case when v_row.transfer_month = v_cur_month then v_row.transfers_used else 0 end;

    if v_row.active_device_id = v_dev then
        if v_label <> '' and v_label <> v_row.active_device_label then
            update public.serial_device_bindings
            set active_device_label = v_label,
                updated_at = now()
            where serial_number = v_serial;
        end if;
        return jsonb_build_object(
            'ok', true,
            'transferred', false,
            'transfers_used', v_used,
            'max_monthly_transfers', v_row.max_monthly_transfers
        );
    end if;

    if not coalesce(p_force_transfer, false) then
        return jsonb_build_object(
            'ok', false,
            'error', 'device_mismatch',
            'active_device_label', v_row.active_device_label,
            'transfers_used', v_used,
            'max_monthly_transfers', v_row.max_monthly_transfers
        );
    end if;

    if v_used >= v_row.max_monthly_transfers then
        return jsonb_build_object(
            'ok', false,
            'error', 'transfer_limit_exceeded',
            'transfers_used', v_used,
            'max_monthly_transfers', v_row.max_monthly_transfers
        );
    end if;

    update public.serial_device_bindings
    set active_device_id = v_dev,
        active_device_label = v_label,
        transfer_month = v_cur_month,
        transfers_used = v_used + 1,
        updated_at = now()
    where serial_number = v_serial;

    return jsonb_build_object(
        'ok', true,
        'transferred', true,
        'transfers_used', v_used + 1,
        'max_monthly_transfers', v_row.max_monthly_transfers
    );
end;
$$;

create or replace function public.serial_upload_config_backup(
    p_serial text,
    p_device_id text,
    p_encrypted_b64 text,
    p_app_version text default ''
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_serial text := upper(trim(coalesce(p_serial, '')));
    v_dev text := trim(coalesce(p_device_id, ''));
    v_row public.serial_device_bindings%rowtype;
begin
    if v_serial = '' or v_dev = '' or coalesce(p_encrypted_b64, '') = '' then
        return jsonb_build_object('ok', false, 'error', 'invalid_params');
    end if;

    if length(p_encrypted_b64) > 2097152 then
        return jsonb_build_object('ok', false, 'error', 'backup_too_large');
    end if;

    select * into v_row
    from public.serial_device_bindings
    where serial_number = v_serial;

    if not found or v_row.active_device_id <> v_dev then
        return jsonb_build_object('ok', false, 'error', 'device_mismatch');
    end if;

    update public.serial_device_bindings
    set encrypted_config_b64 = p_encrypted_b64,
        app_version = left(coalesce(p_app_version, ''), 32),
        backup_updated_at = now(),
        updated_at = now()
    where serial_number = v_serial;

    return jsonb_build_object('ok', true, 'backup_updated_at', now());
end;
$$;

create or replace function public.serial_download_config_backup(
    p_serial text,
    p_device_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_serial text := upper(trim(coalesce(p_serial, '')));
    v_dev text := trim(coalesce(p_device_id, ''));
    v_row public.serial_device_bindings%rowtype;
begin
    if v_serial = '' or v_dev = '' then
        return jsonb_build_object('ok', false, 'error', 'invalid_params');
    end if;

    select * into v_row
    from public.serial_device_bindings
    where serial_number = v_serial;

    if not found or v_row.active_device_id <> v_dev then
        return jsonb_build_object('ok', false, 'error', 'device_mismatch');
    end if;

    if length(coalesce(v_row.encrypted_config_b64, '')) = 0 then
        return jsonb_build_object('ok', false, 'error', 'no_backup');
    end if;

    return jsonb_build_object(
        'ok', true,
        'encrypted_b64', v_row.encrypted_config_b64,
        'app_version', v_row.app_version,
        'backup_updated_at', v_row.backup_updated_at
    );
end;
$$;

revoke all on function public.serial_get_binding_status(text, text) from public;
revoke all on function public.serial_claim_or_verify_device(text, text, text, boolean) from public;
revoke all on function public.serial_upload_config_backup(text, text, text, text) from public;
revoke all on function public.serial_download_config_backup(text, text) from public;

grant execute on function public.serial_get_binding_status(text, text) to anon, authenticated;
grant execute on function public.serial_claim_or_verify_device(text, text, text, boolean) to anon, authenticated;
grant execute on function public.serial_upload_config_backup(text, text, text, text) to anon, authenticated;
grant execute on function public.serial_download_config_backup(text, text) to anon, authenticated;
