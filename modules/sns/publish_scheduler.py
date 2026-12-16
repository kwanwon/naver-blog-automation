# -*- coding: utf-8 -*-
"""Smart anti-spam auto-order SNS publish scheduler (1부→2부 sequential, prime-hour randomized pacing)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from modules.sns.blog_to_shorts import (
    _DRAFT_LOCK,
    _cross_process_lock,
    _get_draft_queue_path,
    approve_and_publish_draft,
    load_draft_queue,
    save_draft_queue,
)
from modules.sns.sns_dispatcher import load_upload_history
from modules.sns.two_track_automator import (
    load_sns_automation_settings,
    update_sns_automation_settings,
)
from utils.path_utils import get_config_dir

_PUBLISH_RUN_LOCK = threading.Lock()
_DAEMON_LOCK = threading.Lock()
_DAEMON_STARTED = False

_STALE_PUBLISHING_MINUTES = 30


def _normalize_naive_now(now: Optional[datetime]) -> datetime:
    if now is None:
        return datetime.now()
    if now.tzinfo is not None:
        return now.astimezone().replace(tzinfo=None)
    return now


def _get_settings_path(settings_path: Optional[str] = None) -> str:
    if settings_path:
        return os.path.abspath(settings_path)
    return os.path.join(get_config_dir(), "sns_automation_settings.json")


def _parse_iso_dt(raw: str) -> Optional[datetime]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(txt[:19], fmt)
        except ValueError:
            continue
    return None


def _fmt_iso_dt(dt: datetime) -> str:
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def get_auto_publish_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Return smart auto-order publish settings persisted in sns_automation_settings.json."""
    defaults: Dict[str, Any] = {
        "enabled": True,
        "daily_limit": 3,
        "event_mode": False,
        "window_start_hour": 9,
        "window_end_hour": 21,
        "min_gap_minutes": 150,
        "series_gap_minutes": 180,
        "meta_series_gap_minutes": 20,
    }
    data = load_sns_automation_settings(settings_path=settings_path)
    if not data:
        return defaults
    try:
        return {
            "enabled": bool(data.get("auto_publish_enabled", True)),
            "daily_limit": max(1, min(5, int(data.get("auto_publish_daily_limit", 3) or 3))),
            "event_mode": bool(data.get("auto_publish_event_mode", False)),
            "window_start_hour": max(6, min(14, int(data.get("auto_publish_window_start_hour", 9) or 9))),
            "window_end_hour": max(17, min(23, int(data.get("auto_publish_window_end_hour", 21) or 21))),
            "min_gap_minutes": max(60, min(480, int(data.get("auto_publish_min_gap_minutes", 150) or 150))),
            "series_gap_minutes": max(120, min(720, int(data.get("auto_publish_series_gap_minutes", 180) or 180))),
            "meta_series_gap_minutes": max(15, min(240, int(data.get("auto_publish_meta_series_gap_minutes", 20) or 20))),
        }
    except Exception:
        return defaults


def save_auto_publish_settings(
    *,
    enabled: Optional[bool] = None,
    daily_limit: Optional[int] = None,
    event_mode: Optional[bool] = None,
    window_start_hour: Optional[int] = None,
    window_end_hour: Optional[int] = None,
    min_gap_minutes: Optional[int] = None,
    series_gap_minutes: Optional[int] = None,
    meta_series_gap_minutes: Optional[int] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically merge smart auto-publish settings without touching other automation keys."""
    updates: Dict[str, Any] = {}
    if enabled is not None:
        updates["auto_publish_enabled"] = bool(enabled)
    if daily_limit is not None:
        updates["auto_publish_daily_limit"] = max(1, min(5, int(daily_limit)))
    if event_mode is not None:
        updates["auto_publish_event_mode"] = bool(event_mode)
    if window_start_hour is not None:
        updates["auto_publish_window_start_hour"] = max(6, min(14, int(window_start_hour)))
    if window_end_hour is not None:
        updates["auto_publish_window_end_hour"] = max(17, min(23, int(window_end_hour)))
    if min_gap_minutes is not None:
        updates["auto_publish_min_gap_minutes"] = max(60, min(480, int(min_gap_minutes)))
    if series_gap_minutes is not None:
        updates["auto_publish_series_gap_minutes"] = max(120, min(720, int(series_gap_minutes)))
    if meta_series_gap_minutes is not None:
        updates["auto_publish_meta_series_gap_minutes"] = max(15, min(240, int(meta_series_gap_minutes)))
    update_sns_automation_settings(updates, settings_path=settings_path)
    return get_auto_publish_settings(settings_path=settings_path)


def get_effective_pacing(settings: Dict[str, Any]) -> Dict[str, int]:
    """Compute effective daily cap and spacing minutes respecting event_mode."""
    base_cap = max(1, min(5, int(settings.get("daily_limit", 3) or 3)))
    base_min_gap = max(60, int(settings.get("min_gap_minutes", 150) or 150))
    base_series_gap = max(120, int(settings.get("series_gap_minutes", 180) or 180))
    event_mode = bool(settings.get("event_mode", False))

    if event_mode:
        return {
            "daily_limit": 5,
            "min_gap_minutes": min(base_min_gap, 120),
            "series_gap_minutes": min(base_series_gap, 150),
            "window_start_hour": int(settings.get("window_start_hour", 9) or 9),
            "window_end_hour": int(settings.get("window_end_hour", 21) or 21),
        }
    return {
        "daily_limit": base_cap,
        "min_gap_minutes": base_min_gap,
        "series_gap_minutes": base_series_gap,
        "window_start_hour": int(settings.get("window_start_hour", 9) or 9),
        "window_end_hour": int(settings.get("window_end_hour", 21) or 21),
    }


def _sort_drafts_for_sequential_schedule(drafts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order drafts chronologically by series/item creation, keeping 1부→2부→3부 strictly ascending."""
    series_earliest: Dict[str, str] = {}
    for d in drafts:
        sname = str(d.get("series_name") or "").strip()
        created = str(d.get("created_at") or "9999-99-99T99:99:99")
        if sname:
            prev = series_earliest.get(sname)
            if prev is None or created < prev:
                series_earliest[sname] = created

    def _key(d: Dict[str, Any]) -> tuple[str, str, int, str]:
        sname = str(d.get("series_name") or "").strip()
        created = str(d.get("created_at") or "9999-99-99T99:99:99")
        group_ts = series_earliest.get(sname, created) if sname else created
        ep_no = int(d.get("episode_number") or 0)
        did = str(d.get("draft_id") or "")
        return (group_ts, sname, ep_no, did)

    return sorted(list(drafts), key=_key)


def _platform_group(platforms: Sequence[str], source_type: str = "") -> str:
    """Separate Field/Drive Reels & Meta-only Reels ('meta') from Blog/AI Shorts ('youtube') for independent pacing."""
    st = str(source_type or "").strip().lower()
    if st in ("field_reel", "drive_reel"):
        return "meta"
    clean = {str(p).strip().lower() for p in (platforms or ()) if str(p).strip()}
    if clean and clean.issubset({"instagram", "facebook"}):
        return "meta"
    return "youtube"


def _compute_schedule_slots(
    drafts_to_schedule: Sequence[Dict[str, Any]],
    existing_queue: Sequence[Dict[str, Any]],
    history_entries: Sequence[Dict[str, Any]],
    settings: Dict[str, Any],
    now: datetime,
    rng: Optional[random.Random] = None,
    first_slot_immediate: bool = False,
) -> Dict[str, datetime]:
    """Assign randomized non-spammy prime-hour timestamps preserving strict 1부→2부→3부 order per platform group."""
    gen = rng if rng is not None else random.Random()
    pacing = get_effective_pacing(settings)
    yt_daily_limit = pacing["daily_limit"]
    yt_min_gap = pacing["min_gap_minutes"]
    yt_series_gap = pacing["series_gap_minutes"]
    yt_win_start = pacing["window_start_hour"]
    yt_win_end = pacing["window_end_hour"]
    is_event = bool(settings.get("event_mode", False))

    scheduling_ids = {str(d.get("draft_id") or "") for d in drafts_to_schedule}
    day_counts_by_grp: Dict[str, Dict[date, int]] = {"youtube": {}, "meta": {}}
    last_global_by_grp: Dict[str, Optional[datetime]] = {"youtube": None, "meta": None}
    last_series_by_grp: Dict[str, str] = {"youtube": "", "meta": ""}
    series_last_dt: Dict[str, datetime] = {}

    def _register_occupied(dt_val: datetime, grp: str = "youtube", sname: str = "") -> None:
        g = "meta" if grp == "meta" else "youtube"
        dc = day_counts_by_grp[g]
        dc[dt_val.date()] = dc.get(dt_val.date(), 0) + 1
        prev_g = last_global_by_grp[g]
        if prev_g is None or dt_val >= prev_g:
            last_global_by_grp[g] = dt_val
            last_series_by_grp[g] = sname
        if sname:
            prev_s = series_last_dt.get(sname)
            if prev_s is None or dt_val > prev_s:
                series_last_dt[sname] = dt_val

    seen_pub_keys: set[str] = set()
    source_by_did: Dict[str, str] = {
        str(it.get("draft_id") or "").strip(): str(it.get("source_type") or "")
        for it in existing_queue
        if str(it.get("draft_id") or "").strip()
    }
    for item in existing_queue:
        did = str(item.get("draft_id") or "")
        if did in scheduling_ids:
            continue
        st = str(item.get("status") or "")
        sname = str(item.get("series_name") or "").strip()
        i_plats = item.get("scheduled_platforms") or item.get("succeeded_platforms") or []
        i_grp = _platform_group(i_plats, str(item.get("source_type") or ""))
        if st == "published":
            dt_v = _parse_iso_dt(str(item.get("published_at") or ""))
            if dt_v is not None:
                _register_occupied(dt_v, i_grp, sname)
                seen_pub_keys.add(did)
        elif st in ("scheduled", "publishing"):
            dt_v = _parse_iso_dt(str(item.get("scheduled_publish_at") or item.get("publishing_started_at") or ""))
            if dt_v is not None:
                _register_occupied(dt_v, i_grp, sname)

    for h in history_entries:
        if not h.get("succeeded"):
            continue
        hdid = str(h.get("draft_id") or "").strip()
        if hdid and hdid in seen_pub_keys:
            continue
        dt_v = _parse_iso_dt(str(h.get("uploaded_at") or ""))
        if dt_v is not None:
            h_src = str(h.get("source_type") or source_by_did.get(hdid, ""))
            h_grp = _platform_group(h.get("succeeded") or h.get("platforms") or [], h_src)
            _register_occupied(dt_v, h_grp)

    ordered = _sort_drafts_for_sequential_schedule(drafts_to_schedule)
    assigned: Dict[str, datetime] = {}

    for idx_d, d in enumerate(ordered):
        did = str(d.get("draft_id") or "")
        sname = str(d.get("series_name") or "").strip()
        src_t = str(d.get("source_type") or "blog").strip().lower()
        d_plats = d.get("scheduled_platforms") or []
        grp = _platform_group(d_plats, src_t)

        if grp == "meta":
            daily_limit = max(3, yt_daily_limit)
            min_gap = 115
            series_gap = max(15, min(240, int(settings.get("meta_series_gap_minutes", 20) or 20)))
            win_start = 8
            win_end = 22
        else:
            daily_limit = yt_daily_limit
            min_gap = yt_min_gap
            series_gap = yt_series_gap
            win_start = yt_win_start
            win_end = yt_win_end

        last_global_dt = last_global_by_grp[grp]
        day_counts = day_counts_by_grp[grp]
        is_same_meta_series = bool(
            grp == "meta"
            and sname
            and sname in series_last_dt
            and (last_series_by_grp["meta"] == sname or int(d.get("episode_number") or 0) > 1)
        )

        if is_same_meta_series:
            s_jitter = gen.randint(1, 4)
            cand = max(
                now + timedelta(minutes=2),
                series_last_dt[sname] + timedelta(minutes=series_gap + s_jitter),
            )
        elif first_slot_immediate and idx_d == 0 and (last_global_dt is None or (now - last_global_dt) >= timedelta(minutes=min_gap)):
            cand = now + timedelta(minutes=2)
        elif last_global_dt is None or (now - last_global_dt) >= timedelta(minutes=min_gap + 15):
            cand = now + timedelta(minutes=gen.randint(3, 12))
        else:
            if grp == "meta":
                jitter = gen.randint(3, 12)
            else:
                jitter = gen.randint(10, 35) if is_event else gen.randint(10, 45)
            cand = max(now + timedelta(minutes=2), last_global_dt + timedelta(minutes=min_gap + jitter))

        if not is_same_meta_series and sname and sname in series_last_dt:
            if grp == "meta":
                s_jitter = gen.randint(1, 4)
            else:
                s_jitter = gen.randint(10, 35) if is_event else gen.randint(10, 40)
            min_series_dt = series_last_dt[sname] + timedelta(minutes=series_gap + s_jitter)
            if cand < min_series_dt:
                cand = min_series_dt

        # Enforce prime human viewing hours (win_start:00 .. win_end:30) and daily_limit
        for _ in range(60):
            if cand.hour < win_start:
                cand = cand.replace(hour=win_start, minute=0, second=0, microsecond=0) + timedelta(
                    minutes=gen.randint(12, 40) if grp == "meta" else gen.randint(12, 58)
                )
            past_window = (cand.hour > win_end) or (cand.hour == win_end and cand.minute > 30)
            day_full = day_counts.get(cand.date(), 0) >= daily_limit
            if past_window or day_full:
                next_day = (cand + timedelta(days=1)).replace(hour=win_start, minute=0, second=0, microsecond=0)
                cand = next_day + timedelta(minutes=gen.randint(15, 45) if grp == "meta" else gen.randint(15, 75))
                continue
            break

        cand = cand.replace(second=0, microsecond=0)
        assigned[did] = cand
        _register_occupied(cand, grp, sname)

    return assigned


def default_platforms_for_source_type(
    source_type: str,
    connected_status: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Return default SNS platforms by track (blog->YouTube only, news->isolated [], all other Shorts/Reels->YouTube+Instagram+Facebook)."""
    st = str(source_type or "").strip().lower()
    if st == "news":
        return []
    if st in ("blog", ""):
        desired = ["youtube"]
    else:
        desired = ["youtube", "instagram", "facebook"]

    if isinstance(connected_status, dict) and connected_status:
        connected = [
            p for p in desired
            if bool((connected_status.get(p) or {}).get("connected"))
            and not bool((connected_status.get(p) or {}).get("expired"))
        ]
        if connected:
            return connected
    return list(desired)


def _effective_routed_platforms(draft_item: Dict[str, Any]) -> List[str]:
    """Resolve effective target platforms for a draft, strictly isolating 'news' and honoring preferred_platforms."""
    src = str(draft_item.get("source_type") or "blog").strip().lower()
    if src == "news":
        return []
    pref = draft_item.get("preferred_platforms")
    if isinstance(pref, (list, tuple)):
        cleaned: List[str] = []
        for p in pref:
            v = str(p or "").strip().lower()
            if v in ("youtube", "instagram", "facebook") and v not in cleaned:
                cleaned.append(v)
        if cleaned:
            return cleaned
    return default_platforms_for_source_type(src)


def schedule_drafts_in_order(
    draft_ids: Optional[Sequence[str]] = None,
    platforms: Optional[Sequence[str]] = ("youtube",),
    youtube_privacy: str = "public",
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    history_path: Optional[str] = None,
    now: Optional[datetime] = None,
    rng: Optional[random.Random] = None,
    start_daemon: bool = True,
    auto_route_by_source: bool = False,
    first_slot_immediate: bool = False,
) -> List[Dict[str, Any]]:
    """Mark selected (or all pending) drafts as scheduled in smart non-spammy sequential slots."""
    use_source_routing = bool(auto_route_by_source) or (platforms is None)
    clean_plats = [str(p).strip().lower() for p in (platforms or ()) if str(p).strip().lower() in ("youtube", "instagram", "facebook")]
    if not clean_plats:
        clean_plats = ["youtube"]
    clean_priv = youtube_privacy if youtube_privacy in ("public", "unlisted", "private") else "public"
    settings = get_auto_publish_settings(settings_path=settings_path)
    cur_now = _normalize_naive_now(now)

    eff_hist_path = history_path or (
        os.path.join(os.path.dirname(os.path.abspath(queue_path)), "sns_upload_history.json")
        if queue_path
        else None
    )
    history = load_upload_history(limit=50, history_path=eff_hist_path)

    scheduled_results: List[Dict[str, Any]] = []
    eff_qpath = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
        items = load_draft_queue(queue_path=queue_path)
        if draft_ids is not None:
            wanted = {str(x).strip() for x in draft_ids if str(x).strip()}
            targets = [
                it for it in items
                if str(it.get("draft_id") or "") in wanted
                and it.get("status") in ("pending_approval", "failed", "partial_failed", "scheduled")
            ]
        else:
            targets = [it for it in items if it.get("status") in ("pending_approval", "partial_failed")]

        if not targets:
            return []

        # Exclude isolated source types (e.g. 'news') BEFORE pulling later episodes of any series
        if use_source_routing:
            targets = [t for t in targets if _effective_routed_platforms(t)]
            if not targets:
                return []

        # Pull any already-scheduled later episodes of the same series into targets so 1부->2부 never inverts
        target_ids = {str(t.get("draft_id") or "") for t in targets}
        series_min_ep: Dict[str, int] = {}
        for t in targets:
            sn = str(t.get("series_name") or "").strip()
            ep_v = int(t.get("episode_number") or 0)
            if sn and ep_v > 0:
                prev_min = series_min_ep.get(sn)
                if prev_min is None or ep_v < prev_min:
                    series_min_ep[sn] = ep_v
        pulled_later_ids: set[str] = set()
        for it in items:
            did = str(it.get("draft_id") or "")
            if did in target_ids or it.get("status") != "scheduled":
                continue
            sn = str(it.get("series_name") or "").strip()
            ep_v = int(it.get("episode_number") or 0)
            if sn in series_min_ep and ep_v > series_min_ep[sn]:
                targets.append(it)
                target_ids.add(did)
                pulled_later_ids.add(did)

        # Pre-populate effective platforms on targets so _compute_schedule_slots routes by platform group
        filtered_targets: List[Dict[str, Any]] = []
        for t in targets:
            tdid = str(t.get("draft_id") or "")
            if tdid not in pulled_later_ids:
                if use_source_routing:
                    routed_p = _effective_routed_platforms(t)
                    if not routed_p:
                        continue
                    t["scheduled_platforms"] = routed_p
                else:
                    t["scheduled_platforms"] = list(clean_plats)
            filtered_targets.append(t)
        targets = filtered_targets
        if not targets:
            return []

        slots = _compute_schedule_slots(
            drafts_to_schedule=targets,
            existing_queue=items,
            history_entries=history,
            settings=settings,
            now=cur_now,
            rng=rng,
            first_slot_immediate=first_slot_immediate,
        )
        ordered_targets = _sort_drafts_for_sequential_schedule(targets)
        order_map = {str(d.get("draft_id") or ""): idx + 1 for idx, d in enumerate(ordered_targets)}

        for it in items:
            did = str(it.get("draft_id") or "")
            if did not in slots:
                continue
            it["status"] = "scheduled"
            it["scheduled_publish_at"] = _fmt_iso_dt(slots[did])
            if did not in pulled_later_ids:
                if use_source_routing:
                    it["scheduled_platforms"] = _effective_routed_platforms(it)
                else:
                    it["scheduled_platforms"] = list(clean_plats)
                it["scheduled_privacy"] = clean_priv
            it["schedule_order"] = order_map.get(did, 1)
            it["last_error"] = ""
            scheduled_results.append({
                "draft_id": did,
                "title": str(it.get("title") or ""),
                "episode_number": int(it.get("episode_number") or 0),
                "total_episodes": int(it.get("total_episodes") or 0),
                "scheduled_publish_at": it["scheduled_publish_at"],
                "platforms": list(it.get("scheduled_platforms") or clean_plats),
            })

        save_draft_queue(items, queue_path=queue_path)

    scheduled_results.sort(key=lambda r: r["scheduled_publish_at"])
    if queue_path is None and start_daemon and os.environ.get("LION_EDITOR_SUBPROCESS") != "1":
        ensure_sns_publish_daemon_started()
    return scheduled_results


def cancel_scheduled_draft(draft_id: str, queue_path: Optional[str] = None) -> bool:
    """Revert a scheduled draft back to pending_approval."""
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        target = next((it for it in items if it.get("draft_id") == draft_id), None)
        if target is None or target.get("status") != "scheduled":
            return False
        target["status"] = "pending_approval"
        target["scheduled_publish_at"] = ""
        target["schedule_order"] = 0
        save_draft_queue(items, queue_path=queue_path)
        return True


def reschedule_all_scheduled_drafts(
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    history_path: Optional[str] = None,
    now: Optional[datetime] = None,
    rng: Optional[random.Random] = None,
) -> List[Dict[str, Any]]:
    """Recalculate slots for all currently scheduled drafts (e.g. after toggling event mode or daily cap)."""
    settings = get_auto_publish_settings(settings_path=settings_path)
    cur_now = _normalize_naive_now(now)
    eff_hist_path = history_path or (
        os.path.join(os.path.dirname(os.path.abspath(queue_path)), "sns_upload_history.json")
        if queue_path
        else None
    )
    history = load_upload_history(limit=50, history_path=eff_hist_path)

    updated: List[Dict[str, Any]] = []
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        scheduled_items = [it for it in items if it.get("status") == "scheduled"]
        if not scheduled_items:
            return []
        slots = _compute_schedule_slots(
            drafts_to_schedule=scheduled_items,
            existing_queue=items,
            history_entries=history,
            settings=settings,
            now=cur_now,
            rng=rng,
        )
        for it in items:
            did = str(it.get("draft_id") or "")
            if did in slots:
                it["scheduled_publish_at"] = _fmt_iso_dt(slots[did])
                updated.append({
                    "draft_id": did,
                    "title": str(it.get("title") or ""),
                    "scheduled_publish_at": it["scheduled_publish_at"],
                })
        save_draft_queue(items, queue_path=queue_path)
    updated.sort(key=lambda r: r["scheduled_publish_at"])
    return updated


def _count_published_today(
    items: Sequence[Dict[str, Any]],
    history_entries: Sequence[Dict[str, Any]],
    today: date,
) -> int:
    seen_dids: set[str] = set()
    count = 0
    for it in items:
        if it.get("status") != "published":
            continue
        dt_v = _parse_iso_dt(str(it.get("published_at") or ""))
        if dt_v is not None and dt_v.date() == today:
            count += 1
            did = str(it.get("draft_id") or "").strip()
            if did:
                seen_dids.add(did)
    for h in history_entries:
        if not h.get("succeeded"):
            continue
        hdid = str(h.get("draft_id") or "").strip()
        if hdid and hdid in seen_dids:
            continue
        dt_v = _parse_iso_dt(str(h.get("uploaded_at") or ""))
        if dt_v is not None and dt_v.date() == today:
            count += 1
    return count


def _has_unpublished_earlier_episode(
    target: Dict[str, Any],
    all_items: Sequence[Dict[str, Any]],
    target_platforms: Optional[Sequence[str]] = None,
) -> bool:
    sname = str(target.get("series_name") or "").strip()
    ep_no = int(target.get("episode_number") or 0)
    if not sname or ep_no <= 1:
        return False
    req_plats = {str(p).strip().lower() for p in (target_platforms or ()) if str(p).strip()}
    for other in all_items:
        if other.get("draft_id") == target.get("draft_id"):
            continue
        if str(other.get("series_name") or "").strip() != sname:
            continue
        other_ep = int(other.get("episode_number") or 0)
        if 0 < other_ep < ep_no:
            o_st = str(other.get("status") or "")
            if o_st == "published":
                continue
            if o_st == "partial_failed" and req_plats:
                o_succ = {str(p).strip().lower() for p in (other.get("succeeded_platforms") or []) if str(p).strip()}
                if req_plats.issubset(o_succ):
                    continue
            return True
    return False


def _count_published_today_by_group(
    items: Sequence[Dict[str, Any]],
    history_entries: Sequence[Dict[str, Any]],
    today: date,
) -> Dict[str, int]:
    counts: Dict[str, int] = {"youtube": 0, "meta": 0}
    seen_dids: set[str] = set()
    source_by_did: Dict[str, str] = {
        str(it.get("draft_id") or "").strip(): str(it.get("source_type") or "")
        for it in items
        if str(it.get("draft_id") or "").strip()
    }
    for it in items:
        if it.get("status") != "published":
            continue
        dt_v = _parse_iso_dt(str(it.get("published_at") or ""))
        if dt_v is not None and dt_v.date() == today:
            grp = _platform_group(
                it.get("scheduled_platforms") or it.get("succeeded_platforms") or [],
                str(it.get("source_type") or ""),
            )
            counts[grp] = counts.get(grp, 0) + 1
            did = str(it.get("draft_id") or "").strip()
            if did:
                seen_dids.add(did)
    for h in history_entries:
        if not h.get("succeeded"):
            continue
        hdid = str(h.get("draft_id") or "").strip()
        if hdid and hdid in seen_dids:
            continue
        dt_v = _parse_iso_dt(str(h.get("uploaded_at") or ""))
        if dt_v is not None and dt_v.date() == today:
            h_src = str(h.get("source_type") or source_by_did.get(hdid, ""))
            grp = _platform_group(h.get("succeeded") or h.get("platforms") or [], h_src)
            counts[grp] = counts.get(grp, 0) + 1
    return counts


def _latest_actual_publish_times_by_group(
    items: Sequence[Dict[str, Any]],
    history_entries: Sequence[Dict[str, Any]],
    cur_now: datetime,
) -> tuple[Dict[str, Optional[datetime]], Dict[str, datetime], Dict[str, str]]:
    latest_by_grp: Dict[str, Optional[datetime]] = {"youtube": None, "meta": None}
    latest_series_by_grp: Dict[str, str] = {"youtube": "", "meta": ""}
    series_latest: Dict[str, datetime] = {}
    seen_dids: set[str] = set()
    source_by_did: Dict[str, str] = {
        str(it.get("draft_id") or "").strip(): str(it.get("source_type") or "")
        for it in items
        if str(it.get("draft_id") or "").strip()
    }
    for it in items:
        if it.get("status") != "published":
            continue
        dt_v = _parse_iso_dt(str(it.get("published_at") or ""))
        if dt_v is None or dt_v > cur_now:
            continue
        did = str(it.get("draft_id") or "").strip()
        if did:
            seen_dids.add(did)
        grp = _platform_group(
            it.get("scheduled_platforms") or it.get("succeeded_platforms") or [],
            str(it.get("source_type") or ""),
        )
        sn = str(it.get("series_name") or "").strip()
        if latest_by_grp[grp] is None or dt_v >= latest_by_grp[grp]:  # type: ignore[operator]
            latest_by_grp[grp] = dt_v
            latest_series_by_grp[grp] = sn
        if sn:
            prev_s = series_latest.get(sn)
            if prev_s is None or dt_v > prev_s:
                series_latest[sn] = dt_v
    for h in history_entries:
        if not h.get("succeeded"):
            continue
        hdid = str(h.get("draft_id") or "").strip()
        if hdid and hdid in seen_dids:
            continue
        dt_v = _parse_iso_dt(str(h.get("uploaded_at") or ""))
        if dt_v is None or dt_v > cur_now:
            continue
        h_src = str(h.get("source_type") or source_by_did.get(hdid, ""))
        grp = _platform_group(h.get("succeeded") or h.get("platforms") or [], h_src)
        if latest_by_grp[grp] is None or dt_v > latest_by_grp[grp]:  # type: ignore[operator]
            latest_by_grp[grp] = dt_v
            latest_series_by_grp[grp] = ""
    return latest_by_grp, series_latest, latest_series_by_grp


def _latest_actual_publish_times(
    items: Sequence[Dict[str, Any]],
    history_entries: Sequence[Dict[str, Any]],
    cur_now: datetime,
) -> tuple[Optional[datetime], Dict[str, datetime]]:
    """Return (latest_global_dt, {series_name: latest_published_dt}) from actual past publishes <= cur_now."""
    latest_global: Optional[datetime] = None
    series_latest: Dict[str, datetime] = {}
    for it in items:
        if it.get("status") != "published":
            continue
        dt_v = _parse_iso_dt(str(it.get("published_at") or ""))
        if dt_v is None or dt_v > cur_now:
            continue
        if latest_global is None or dt_v > latest_global:
            latest_global = dt_v
        sn = str(it.get("series_name") or "").strip()
        if sn:
            prev_s = series_latest.get(sn)
            if prev_s is None or dt_v > prev_s:
                series_latest[sn] = dt_v
    for h in history_entries:
        if not h.get("succeeded"):
            continue
        dt_v = _parse_iso_dt(str(h.get("uploaded_at") or ""))
        if dt_v is None or dt_v > cur_now:
            continue
        if latest_global is None or dt_v > latest_global:
            latest_global = dt_v
    return latest_global, series_latest


def maybe_run_scheduled_sns_publish(
    now: Optional[datetime] = None,
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    config_path: Optional[str] = None,
    history_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Publish at most one due scheduled Shorts draft safely with anti-spam cap & 1부→2부 dependency guard."""
    if not _PUBLISH_RUN_LOCK.acquire(blocking=False):
        return None
    claimed: Optional[Dict[str, Any]] = None
    eff_qpath = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    try:
        settings = get_auto_publish_settings(settings_path=settings_path)
        if not settings.get("enabled", True):
            return None

        cur_now = _normalize_naive_now(now)
        pacing = get_effective_pacing(settings)
        eff_hist_path = history_path or (
            os.path.join(os.path.dirname(os.path.abspath(queue_path)), "sns_upload_history.json")
            if queue_path
            else None
        )
        history = load_upload_history(limit=50, history_path=eff_hist_path)

        with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
            items = load_draft_queue(queue_path=queue_path)
            dirty = False

            # Recover stale stuck 'publishing' (>30 min) to 'failed' (never blind-retrying ambiguous crash)
            for it in items:
                if it.get("status") == "publishing":
                    started = _parse_iso_dt(str(it.get("publishing_started_at") or ""))
                    if started is None or (cur_now - started) >= timedelta(minutes=_STALE_PUBLISHING_MINUTES):
                        it["status"] = "failed"
                        it["last_error"] = "이전 업로드 중단됨 — 중복 방지를 위해 확인 후 재시도 필요"
                        dirty = True

            win_start = pacing["window_start_hour"]
            win_end = pacing["window_end_hour"]
            today_by_grp = _count_published_today_by_group(items, history, cur_now.date())
            latest_by_grp, series_latest_pub, latest_series_by_grp = _latest_actual_publish_times_by_group(
                items, history, cur_now
            )

            due_candidates: List[tuple[datetime, int, Dict[str, Any]]] = []
            for it in items:
                if it.get("status") != "scheduled":
                    continue
                sched_dt = _parse_iso_dt(str(it.get("scheduled_publish_at") or ""))
                if sched_dt is None or sched_dt > cur_now:
                    continue
                req_plats = list(it.get("scheduled_platforms") or ["youtube"])
                grp = _platform_group(req_plats, str(it.get("source_type") or ""))
                if grp == "meta":
                    g_win_start, g_win_end = 8, 22
                    g_daily_limit = max(3, pacing["daily_limit"])
                    g_min_gap = 115
                    g_series_gap = max(15, min(240, int(settings.get("meta_series_gap_minutes", 20) or 20)))
                else:
                    g_win_start, g_win_end = win_start, win_end
                    g_daily_limit = pacing["daily_limit"]
                    g_min_gap = pacing["min_gap_minutes"]
                    g_series_gap = pacing["series_gap_minutes"]

                in_win = (g_win_start <= cur_now.hour < g_win_end) or (cur_now.hour == g_win_end and cur_now.minute <= 30)
                if not in_win:
                    continue
                if today_by_grp.get(grp, 0) >= g_daily_limit:
                    continue
                sname = str(it.get("series_name") or "").strip()
                ep_no = int(it.get("episode_number") or 0)
                is_same_meta_series_pub = bool(
                    grp == "meta"
                    and sname
                    and ep_no > 1
                    and sname in series_latest_pub
                    and latest_series_by_grp.get("meta") == sname
                )
                last_g_dt = latest_by_grp.get(grp)
                if not is_same_meta_series_pub and last_g_dt is not None and (cur_now - last_g_dt) < timedelta(minutes=g_min_gap):
                    continue
                if _has_unpublished_earlier_episode(it, items, target_platforms=req_plats):
                    continue
                if sname and ep_no > 1 and sname in series_latest_pub:
                    if (cur_now - series_latest_pub[sname]) < timedelta(minutes=g_series_gap):
                        continue
                due_candidates.append((sched_dt, ep_no, it))

            if due_candidates:
                due_candidates.sort(key=lambda tup: (tup[0], tup[1]))
                chosen = due_candidates[0][2]
                chosen["status"] = "publishing"
                chosen["publishing_started_at"] = _fmt_iso_dt(cur_now)
                dirty = True
                claimed = {
                    "draft_id": str(chosen.get("draft_id") or ""),
                    "title": str(chosen.get("title") or ""),
                    "platforms": list(chosen.get("scheduled_platforms") or ["youtube"]),
                    "privacy": str(chosen.get("scheduled_privacy") or "public"),
                }

            if dirty:
                save_draft_queue(items, queue_path=queue_path)

        if not claimed:
            return None

        print(
            f"[Step 1] [PublishScheduler] 예약 숏츠 자동 발행 시작: "
            f"{claimed['title']} ({', '.join(claimed['platforms'])}) (상태: 시도)"
        )
        pub_res = approve_and_publish_draft(
            claimed["draft_id"],
            platforms=claimed["platforms"],
            youtube_privacy=claimed["privacy"],
            queue_path=queue_path,
            config_path=config_path,
            already_claimed=True,
            history_path=eff_hist_path,
        )
        print(
            f"[Step 3] [PublishScheduler] 예약 숏츠 자동 발행 완료: "
            f"{claimed['title']} (성공 {len(pub_res.get('succeeded') or [])}) (상태: 성공)"
        )
        return {
            "draft_id": claimed["draft_id"],
            "title": claimed["title"],
            "publish_result": pub_res,
        }
    except Exception as ex:
        print(f"[Step 3] [PublishScheduler] 예약 숏츠 자동 발행 오류: {ex} (상태: 실패)")
        if claimed and claimed.get("draft_id"):
            try:
                with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
                    latest = load_draft_queue(queue_path=queue_path)
                    for it in latest:
                        if it.get("draft_id") == claimed["draft_id"] and it.get("status") == "publishing":
                            it["status"] = "failed"
                            it["last_error"] = str(ex)
                            save_draft_queue(latest, queue_path=queue_path)
                            break
            except Exception:
                pass
        return {"error": str(ex)}
    finally:
        _PUBLISH_RUN_LOCK.release()


def ensure_sns_publish_daemon_started(poll_interval_sec: float = 60.0) -> bool:
    """Start idempotent singleton background daemon checking due scheduled Shorts every 60s."""
    global _DAEMON_STARTED
    with _DAEMON_LOCK:
        if _DAEMON_STARTED:
            return False
        _DAEMON_STARTED = True

    interval = max(15.0, float(poll_interval_sec or 60.0))

    def _loop() -> None:
        while True:
            try:
                from modules.sns.reel_drive_watcher import maybe_process_reel_drive_folder

                maybe_process_reel_drive_folder()
            except Exception:
                pass
            try:
                maybe_run_scheduled_sns_publish()
            except Exception:
                pass
            try:
                from modules.sns.comment_manager import maybe_sync_comments_background

                maybe_sync_comments_background()
            except Exception:
                pass
            time.sleep(interval)

    threading.Thread(target=_loop, name="sns-publish-scheduler", daemon=True).start()
    return True
