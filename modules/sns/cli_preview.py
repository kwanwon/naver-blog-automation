# -*- coding: utf-8 -*-
"""Command-line preview helper for testing Full-Auto and Semi-Auto Shorts rendering."""

from __future__ import annotations

import argparse
import os
import sys

from modules.sns.models import VALID_VOICES, ShortsStoryboard
from modules.sns.shorts_pipeline import build_storyboard, render_storyboard


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(
        description="v2.0 Shorts/Reels 9:16 builder CLI (isolated from Naver modules)"
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        default=[],
        help="Input photo/video paths or directories (optional if --topic is provided)",
    )
    parser.add_argument("--topic", default="", help="Topic keyword to auto-match local dojo folders")
    parser.add_argument("--memo", default="", help="Field memo or theme for AI copywriter")
    parser.add_argument(
        "--theme",
        choices=["action", "news", "kids", "series"],
        default="action",
        help="Visual theme preset (default: action)",
    )
    parser.add_argument(
        "--voice",
        choices=sorted(VALID_VOICES),
        default="male_news",
        help="Narrator voice profile (default: male_news)",
    )
    parser.add_argument("--series", default="", help="Optional series name (e.g. '합기도 뉴스')")
    parser.add_argument("--ep", type=int, default=0, help="Series episode number (0 = auto increment)")
    parser.add_argument("--source-note", default="", help="Optional source attribution note for news")
    parser.add_argument("--out", required=True, help="Output MP4 file path")
    parser.add_argument("--save-plan", default="", help="Save generated storyboard JSON to path")
    parser.add_argument("--from-plan", default="", help="Render directly from an existing storyboard JSON")
    parser.add_argument("--no-ai", action="store_true", help="Disable AI copywriter and use offline fallback")
    parser.add_argument("--no-vision", action="store_true", help="Send text memo only without image thumbnails")
    parser.add_argument(
        "--pace",
        choices=["fast", "standard", "teaching", "news", "relaxed"],
        default="standard",
        help="Target Shorts pacing preset (default: standard)",
    )
    parser.add_argument("--bgm", default="auto", help="BGM path, 'auto', or 'none' (default: auto)")
    parser.add_argument("--with-outro", action="store_true", help="Enable dojo branding outro card")
    parser.add_argument("--no-outro", action="store_true", help="Disable dojo branding outro card")
    parser.add_argument("--max-scenes", type=int, default=8, help="Maximum scenes to include (default: 8)")

    args = parser.parse_args(argv)

    if args.from_plan:
        storyboard = ShortsStoryboard.load(args.from_plan)
    else:
        if not args.inputs and not args.topic:
            parser.error("Either --inputs or --topic is required unless --from-plan is specified.")
        storyboard = build_storyboard(
            media_paths=args.inputs,
            memo=args.memo,
            mode="semi" if args.save_plan else "auto",
            use_ai=not args.no_ai,
            use_vision=not args.no_vision,
            bgm_path=args.bgm,
            max_scenes=args.max_scenes,
            pace=args.pace,
            topic=args.topic,
            theme=args.theme,
            voice_style=args.voice,
            series_name=args.series,
            episode_number=args.ep,
            source_note=args.source_note,
        )

    if args.with_outro:
        storyboard.outro.enabled = True
    if args.no_outro:
        storyboard.outro.enabled = False
    if args.bgm and args.bgm.lower() == "none":
        storyboard.bgm_path = ""
    elif args.bgm and args.bgm.lower() != "auto":
        if not os.path.isfile(args.bgm):
            raise FileNotFoundError(f"BGM 파일을 찾을 수 없습니다: {args.bgm}")
        storyboard.bgm_path = os.path.abspath(args.bgm)

    if args.save_plan:
        saved = storyboard.save(args.save_plan)
        print(f"[Step 1] [CliPreview] 스토리보드 JSON 저장 완료 -> {saved} (상태: 성공)")

    def _progress(step: int, total: int, message: str) -> None:
        print(f"  [{step}/{total}] {message}")

    out_path = render_storyboard(storyboard, args.out, on_progress=_progress)
    print(f"✅ 최종 숏츠 생성 완료: {out_path}")
    print(f"   테마/성우: {storyboard.theme} / {storyboard.voice_style}")
    print(f"   제목: {storyboard.title}")
    print(f"   해시태그: {' '.join('#' + t for t in storyboard.hashtags)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
