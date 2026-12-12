#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""macOS Dock icon & bundle name helper for Flet desktop viewer."""

import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Optional


def _get_flet_desktop_version() -> str:
    """Return installed flet_desktop version string with safe fallback."""
    try:
        import flet_desktop.version as fd_ver

        ver = str(getattr(fd_ver, "version", "") or "").strip()
        if ver:
            return ver
    except Exception:
        pass
    return "0.28.3"


def _get_flet_archive_path() -> Optional[Path]:
    """Locate bundled flet-macos.tar.gz inside flet_desktop package."""
    try:
        from flet_desktop import get_package_bin_dir

        tar_path = Path(get_package_bin_dir()) / "flet-macos.tar.gz"
        if tar_path.is_file():
            return tar_path
    except Exception:
        pass
    return None


def _build_icns_from_image(image_path: Path) -> Optional[bytes]:
    """Convert PNG/JPEG icon image into macOS .icns bytes using sips and iconutil."""
    sips_bin = "/usr/bin/sips"
    iconutil_bin = "/usr/bin/iconutil"
    if not os.path.exists(sips_bin) or not os.path.exists(iconutil_bin):
        return None

    icon_entries = [
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    ]

    with tempfile.TemporaryDirectory(prefix="mac_icns_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        iconset_dir = tmp_path / "AppIcon.iconset"
        iconset_dir.mkdir(parents=True, exist_ok=True)
        out_icns = tmp_path / "AppIcon.icns"

        for filename, size in icon_entries:
            out_png = iconset_dir / filename
            # Convert explicitly to PNG because assets/icon.png may store JPEG bytes
            res = subprocess.run(
                [
                    sips_bin,
                    "-s",
                    "format",
                    "png",
                    "-z",
                    str(size),
                    str(size),
                    str(image_path),
                    "--out",
                    str(out_png),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
            if res.returncode != 0 or not out_png.is_file():
                return None

        res_iconutil = subprocess.run(
            [iconutil_bin, "-c", "icns", str(iconset_dir), "-o", str(out_icns)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if res_iconutil.returncode != 0 or not out_icns.is_file():
            return None

        return out_icns.read_bytes()


def _resolve_icon_source(base_dir: Optional[str] = None):
    """Locate icon source as ('icns', bytes, None) or ('image', raw_bytes, Path)."""
    # 1) Packaged .app Info.plist -> Resources/<CFBundleIconFile>
    try:
        exe_path = Path(sys.executable).resolve()
        contents_candidates = [exe_path.parent.parent, exe_path.parent.parent / "Contents"]
        for contents_dir in contents_candidates:
            plist_path = contents_dir / "Info.plist"
            if plist_path.is_file():
                with open(plist_path, "rb") as fp:
                    pl = plistlib.load(fp)
                icon_name = str(pl.get("CFBundleIconFile") or "").strip()
                if icon_name:
                    if not icon_name.endswith(".icns"):
                        icon_name = f"{icon_name}.icns"
                    bundle_icns = contents_dir / "Resources" / icon_name
                    if bundle_icns.is_file():
                        return ("icns", bundle_icns.read_bytes(), None)
    except Exception:
        pass

    repo_root = Path(__file__).resolve().parent.parent
    search_bases = []
    if base_dir:
        search_bases.append(Path(base_dir))
    if repo_root not in search_bases:
        search_bases.append(repo_root)

    # 2) Pre-built .icns under assets/
    for root in search_bases:
        icns_candidate = root / "assets" / "icon.icns"
        if icns_candidate.is_file():
            try:
                return ("icns", icns_candidate.read_bytes(), None)
            except Exception:
                pass

    # 3) Fallback: image under assets/icon.png (converted only on cache miss)
    for root in search_bases:
        png_candidate = root / "assets" / "icon.png"
        if png_candidate.is_file():
            try:
                return ("image", png_candidate.read_bytes(), png_candidate)
            except Exception:
                pass

    return (None, None, None)


def _safe_extract_tar_gz(tar_path: Path, dest_dir: Path) -> None:
    """Safely extract tar.gz into dest_dir, rejecting path traversal and unsafe links."""
    dest_root = dest_dir.resolve()
    with tarfile.open(str(tar_path), "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            member_path = (dest_root / member.name).resolve()
            if member_path != dest_root and dest_root not in member_path.parents:
                raise RuntimeError(f"Unsafe tar member path: {member.name}")
            if member.issym():
                link_target = (member_path.parent / member.linkname).resolve()
                if link_target != dest_root and dest_root not in link_target.parents:
                    raise RuntimeError(f"Unsafe symlink target in tar: {member.name} -> {member.linkname}")
            elif member.islnk():
                link_target = (dest_root / member.linkname).resolve()
                if link_target != dest_root and dest_root not in link_target.parents:
                    raise RuntimeError(f"Unsafe hardlink target in tar: {member.name} -> {member.linkname}")
        extract_kwargs = {"filter": "fully_trusted"} if sys.version_info >= (3, 12) else {}
        tar.extractall(path=str(dest_root), members=members, **extract_kwargs)


def prepare_macos_flet_dock_icon(
    base_dir: Optional[str] = None,
    app_display_name: str = "블로그자동화",
    bundle_id: str = "com.lionhapkido.blogautomation.viewer",
    cache_root: Optional[Path] = None,
) -> Optional[str]:
    """Prepare custom-branded Flet.app viewer on macOS and point FLET_VIEW_PATH to it."""
    if sys.platform != "darwin":
        return None

    print("[Step 1] [MacDockIcon] macOS Dock 전용 뷰어 아이콘 준비 (상태: 시도)")

    icon_kind, source_bytes, source_path = _resolve_icon_source(base_dir=base_dir)
    if not icon_kind or not source_bytes:
        print("[Step 1] [MacDockIcon] 아이콘 파일(.icns/.png)을 찾지 못해 기본 아이콘 사용 (상태: 실패)")
        return None

    flet_ver = _get_flet_desktop_version()
    icon_hash = hashlib.sha256(source_bytes).hexdigest()[:12]
    resolved_cache_root = (
        Path(cache_root)
        if cache_root is not None
        else Path.home() / "Library" / "Caches" / "BlogAutomation" / "flet_view"
    )
    resolved_cache_root.mkdir(parents=True, exist_ok=True)

    target_dir = resolved_cache_root / f"{flet_ver}_{icon_hash}"
    target_app = target_dir / "BlogAutomation.app"
    marker = target_dir / ".ready_v1"

    if (
        marker.is_file()
        and (target_app / "Contents" / "MacOS" / "Flet").is_file()
        and (target_app / "Contents" / "Resources" / "AppIcon.icns").is_file()
    ):
        os.environ["FLET_VIEW_PATH"] = str(target_dir)
        print(f"[Step 1] [MacDockIcon] 캐시된 전용 뷰어 연결 완료: {target_app} (상태: 성공)")
        return str(target_dir)

    icns_bytes = source_bytes if icon_kind == "icns" else _build_icns_from_image(source_path)
    if not icns_bytes:
        print("[Step 1] [MacDockIcon] .icns 아이콘 변환 실패로 기본 아이콘 사용 (상태: 실패)")
        return None

    stage_dir = Path(tempfile.mkdtemp(dir=str(resolved_cache_root), prefix=".stage_"))
    try:
        tar_path = _get_flet_archive_path()
        cached_flet_app = Path.home() / ".flet" / "bin" / f"flet-{flet_ver}" / "Flet.app"

        if tar_path is not None:
            _safe_extract_tar_gz(tar_path, stage_dir)
        elif cached_flet_app.is_dir():
            # Preserve macOS Framework symlinks so ad-hoc codesign stays valid
            shutil.copytree(cached_flet_app, stage_dir / "Flet.app", symlinks=True)
        else:
            print("[Step 1] [MacDockIcon] Flet 뷰어 아카이브 또는 캐시 앱을 찾지 못함 (상태: 실패)")
            return None

        extracted_apps = [p for p in stage_dir.iterdir() if p.is_dir() and p.name.endswith(".app")]
        if not extracted_apps:
            print("[Step 1] [MacDockIcon] 추출된 .app 번들이 없습니다 (상태: 실패)")
            return None

        staged_app = stage_dir / "BlogAutomation.app"
        if extracted_apps[0] != staged_app:
            extracted_apps[0].rename(staged_app)

        resources_dir = staged_app / "Contents" / "Resources"
        resources_dir.mkdir(parents=True, exist_ok=True)
        (resources_dir / "AppIcon.icns").write_bytes(icns_bytes)

        # Remove bundled Assets.car so macOS renders AppIcon.icns instead of default Flet logo
        assets_car = resources_dir / "Assets.car"
        if assets_car.exists():
            assets_car.unlink()

        plist_path = staged_app / "Contents" / "Info.plist"
        with open(plist_path, "rb") as fp:
            pl = plistlib.load(fp)
        pl.pop("CFBundleIconName", None)
        pl["CFBundleIconFile"] = "AppIcon.icns"
        pl["CFBundleName"] = app_display_name
        pl["CFBundleDisplayName"] = app_display_name
        pl["CFBundleIdentifier"] = bundle_id
        with open(plist_path, "wb") as fp:
            plistlib.dump(pl, fp)

        # Clear quarantine/Finder metadata before signing (best-effort)
        try:
            subprocess.run(
                ["/usr/bin/xattr", "-cr", str(staged_app)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
        except Exception:
            pass

        codesign_res = subprocess.run(
            ["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(staged_app)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        )
        if codesign_res.returncode != 0:
            print(
                f"[Step 1] [MacDockIcon] ad-hoc 코드 서명 실패 (rc={codesign_res.returncode}): "
                f"{(codesign_res.stdout or '').strip()} (상태: 실패)"
            )
            return None

        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged_app), str(target_app))
        os.utime(target_app, None)
        marker.write_text("ready\n", encoding="utf-8")

        # Cleanup stale cache versions (best-effort)
        for item in resolved_cache_root.iterdir():
            if item.is_dir() and item.name != target_dir.name and not item.name.startswith("."):
                shutil.rmtree(item, ignore_errors=True)

        os.environ["FLET_VIEW_PATH"] = str(target_dir)
        print(f"[Step 1] [MacDockIcon] 전용 뷰어 번들 생성 및 적용 완료: {target_app} (상태: 성공)")
        return str(target_dir)
    except Exception as exc:
        print(f"[Step 1] [MacDockIcon] 전용 뷰어 준비 중 오류: {exc} (상태: 실패)")
        return None
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
