-- ============================================================
-- 라이온 블로그 자동화 - 1PC 기기 바인딩 & 시리얼 클라우드 설정 백업 마이그레이션
-- (모바일 포털 전용 Supabase 프로젝트 SQL Editor에서 1회 실행)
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

-- (1) 현재 시리얼의 PC 등록 상태 및 월 남은 이전 횟수 조회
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

-- (2) 1PC 기기 등록 / 검증 / 기기 이전 (월 3회 제한, 이전 시 기존 PC 자동 해제)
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

-- (3) 시리얼 암호화 설정 클라우드 업로드 (활성 PC만 허용, 2MB 상한)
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

-- (4) 클라우드 암호화 설정 다운로드 (활성 PC만 허용)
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
