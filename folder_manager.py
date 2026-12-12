#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import json
from datetime import datetime
import unicodedata

from utils.path_utils import (
    SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
    resolve_blog_cafe_photo_dir,
)


class ImageFolderManager:
    """이미지 폴더 순환 관리 클래스"""

    IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
    MEDIA_EXTS = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.mp4', '.mov', '.avi', '.mkv', '.webm')

    def __init__(self, base_dir=None, platform='blog'):
        self.base_dir = base_dir if base_dir else os.path.abspath(".")
        self.platform = platform
        self.photo_root_name = SHARED_BLOG_CAFE_PHOTO_DIR_NAME
        self.rules_filename = 'smart_folder_rules.json'
        self.config_file = os.path.join(self.base_dir, 'config', 'folder_index.json')
        self.ensure_config_dir()

    def _get_photo_root_dir(self):
        """Return existing unified Blog+Cafe photo root under base_dir, or None."""
        resolved = resolve_blog_cafe_photo_dir(self.base_dir, create=False)
        if resolved and os.path.isdir(resolved):
            return resolved
        return None

    def _allowed_exts(self):
        """Exclude video extensions for Cafe while keeping full media for Blog."""
        return self.IMAGE_EXTS if self.platform == 'cafe' else self.MEDIA_EXTS

    def _is_rotation_folder(self, folder_name):
        """Return True when folder_name is a numbered rotation folder (not a topic folder)."""
        norm_name = unicodedata.normalize('NFC', folder_name or '').strip()
        return (
            norm_name.startswith('default_images')
            or norm_name.startswith('cafe_images')
            or norm_name.startswith('카페사진_')
        )

    def _resolve_existing_dir(self, parent_dir, folder_name):
        """Resolve a subfolder path under parent_dir across macOS NFD/NFC normalization."""
        if not parent_dir or not folder_name:
            return None
        candidate = os.path.join(parent_dir, folder_name)
        if os.path.exists(candidate):
            return candidate
        for form in ('NFC', 'NFD'):
            alt = os.path.join(parent_dir, unicodedata.normalize(form, folder_name))
            if os.path.exists(alt):
                return alt
        return None
    
    def ensure_config_dir(self):
        """config 디렉토리가 없으면 생성"""
        config_dir = os.path.dirname(self.config_file)
        if not os.path.exists(config_dir):
            os.makedirs(config_dir, exist_ok=True)
    
    def get_available_folders(self):
        """사용 가능한 이미지 폴더 목록 반환"""
        folders = []
        
        # 통합 사진 루트 경로를 먼저 확인 (미존재 시 base_dir 폴백)
        photo_root_dir = self._get_photo_root_dir()
        search_base = photo_root_dir if photo_root_dir else self.base_dir
        
        if self.platform == 'cafe':
            default_folder = self._resolve_existing_dir(search_base, 'default_images')
            if default_folder and self._has_images(default_folder):
                folders.append(os.path.basename(default_folder))
            for prefix in ('default_images', '카페사진', 'cafe_images'):
                for i in range(1, 11):
                    folder_name = f'{prefix}_{i}'
                    resolved = self._resolve_existing_dir(search_base, folder_name)
                    if resolved and self._has_images(resolved):
                        folders.append(os.path.basename(resolved))
            return folders
        
        # default_images 폴더 확인
        default_folder = self._resolve_existing_dir(search_base, 'default_images')
        if default_folder and self._has_images(default_folder):
            folders.append(os.path.basename(default_folder))
        
        # default_images_1부터 default_images_10까지 확인
        for i in range(1, 11):
            folder_name = f'default_images_{i}'
            folder_path = self._resolve_existing_dir(search_base, folder_name)
            if folder_path and self._has_images(folder_path):
                folders.append(os.path.basename(folder_path))
        
        return folders
    
    def _has_images(self, folder_path):
        """폴더에 허용된 미디어 파일이 있는지 확인 (카페는 동영상 제외)"""
        allowed_exts = self._allowed_exts()
        try:
            for file in os.listdir(folder_path):
                if not file.startswith('.') and file.lower().endswith(allowed_exts):
                    return True
            return False
        except Exception:
            return False
    
    def load_folder_index(self):
        """현재 폴더 인덱스 로드"""
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    return data.get('current_index', 0)
            return 0
        except Exception as e:
            print(f"폴더 인덱스 로드 오류: {e}")
            return 0
    
    def save_folder_index(self, index):
        """폴더 인덱스 저장"""
        try:
            data = {
                'current_index': index,
                'last_updated': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"폴더 인덱스 저장 오류: {e}")
    
    def get_current_folder(self):
        """현재 사용할 폴더 반환"""
        available_folders = self.get_available_folders()
        if not available_folders:
            print("사용 가능한 이미지 폴더가 없습니다.")
            return None
        
        current_index = self.load_folder_index()
        
        # 인덱스가 폴더 수를 초과하면 0으로 리셋
        if current_index >= len(available_folders):
            current_index = 0
        
        current_folder = available_folders[current_index]
        print(f"현재 사용할 폴더: {current_folder} (인덱스: {current_index}/{len(available_folders)-1})")
        
        return current_folder
    
    def get_next_folder(self):
        """다음 폴더로 이동하고 폴더명 반환"""
        available_folders = self.get_available_folders()
        if not available_folders:
            print("사용 가능한 이미지 폴더가 없습니다.")
            return None
        
        current_index = self.load_folder_index()
        next_index = (current_index + 1) % len(available_folders)
        
        # 다음 인덱스 저장
        self.save_folder_index(next_index)
        
        next_folder = available_folders[next_index]
        print(f"다음 폴더로 이동: {next_folder} (인덱스: {next_index}/{len(available_folders)-1})")
        
        return next_folder
    
    def get_folder_path(self, folder_name):
        """폴더명으로 전체 경로 반환 (통합 사진 루트 우선 탐색 및 macOS 자모음 정규화 처리)"""
        if not folder_name:
            return None
            
        # 1. 통합 사진 루트('자동포스팅용블로그-카페사진폴더' 또는 레거시 '블로그사진폴더') 하위 경로를 1순위로 검사
        photo_root_dir = self._get_photo_root_dir()
        if photo_root_dir:
            resolved = self._resolve_existing_dir(photo_root_dir, folder_name)
            return resolved if resolved else os.path.join(photo_root_dir, folder_name)
            
        # 2. 2순위 디렉토리 (프로젝트 루트 기준)
        resolved_fallback = self._resolve_existing_dir(self.base_dir, folder_name)
        return resolved_fallback if resolved_fallback else os.path.join(self.base_dir, folder_name)
    
    def get_images_from_folder(self, folder_name):
        """특정 폴더에서 허용된 미디어 파일 목록 반환 (카페는 동영상 제외)"""
        folder_path = self.get_folder_path(folder_name)
        if not folder_path or not os.path.exists(folder_path):
            return []
        
        images = []
        allowed_exts = self._allowed_exts()
        try:
            for file in os.listdir(folder_path):
                if not file.startswith('.') and file.lower().endswith(allowed_exts):
                    full_path = os.path.join(folder_path, file)
                    images.append(full_path)
        except Exception as e:
            print(f"폴더 {folder_name}에서 이미지 읽기 오류: {e}")
        
        return sorted(images)
    
    def reset_folder_index(self):
        """폴더 인덱스를 0으로 리셋"""
        self.save_folder_index(0)
        print("폴더 인덱스가 0으로 리셋되었습니다.")
    
    def show_folder_status(self):
        """현재 폴더 상태 출력"""
        available_folders = self.get_available_folders()
        current_index = self.load_folder_index()
        
        print(f"\n=== 이미지 폴더 상태 ===")
        print(f"사용 가능한 폴더 수: {len(available_folders)}")
        print(f"현재 인덱스: {current_index}")
        
        for i, folder in enumerate(available_folders):
            marker = "👉" if i == current_index else "  "
            image_count = len(self.get_images_from_folder(folder))
            print(f"{marker} {i}: {folder} ({image_count}장)")
        print("========================\n") 

    def load_smart_rules(self):
        """Load AI folder keyword mapping rules from JSON."""
        rules_file = os.path.join(self.base_dir, 'config', self.rules_filename)
        if not os.path.exists(rules_file):
            return {}
        try:
            with open(rules_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading smart rules: {e}")
            return {}

    def save_smart_rules(self, rules):
        """Save AI folder keyword mapping rules to JSON."""
        rules_file = os.path.join(self.base_dir, 'config', self.rules_filename)
        rules_dir = os.path.dirname(rules_file)
        if not os.path.exists(rules_dir):
            os.makedirs(rules_dir, exist_ok=True)
        try:
            with open(rules_file, 'w', encoding='utf-8') as f:
                json.dump(rules, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"Error saving smart rules: {e}")

    def get_all_subfolders(self):
        """Scan and return all subfolders containing image files, excluding system and rotation folders."""
        excluded_dirs = {
            'venv', '.venv', '.git', '.agent', '.agents', '.cursor', 'modules', 'config', 'logs',
            'temp', 'chromedriver', 'chrome_profile', '__pycache__', 'scratch', 'tests', 'build',
            'dist', 'assets', 'resources', 'installer', 'settings', '_temp_upload', 'chrome_data',
            'naver_automation_profile', 'manual_chrome_profile', 'default_images', 'temp_images'
        }
        
        folders = []
        
        # Check unified photo root priority (자동포스팅용블로그-카페사진폴더 / legacy 블로그사진폴더)
        photo_root_dir = self._get_photo_root_dir()
        scan_base = photo_root_dir if photo_root_dir else self.base_dir
        
        try:
            for item in os.listdir(scan_base):
                item_path = os.path.join(scan_base, item)
                if (
                    os.path.isdir(item_path)
                    and item not in excluded_dirs
                    and not item.startswith('.')
                    and not self._is_rotation_folder(item)
                ):
                    if self._has_images(item_path):
                        # Store relative path from scan_base
                        folders.append(item)
        except Exception as e:
            print(f"Error scanning subfolders: {e}")
            
        return folders

    def get_folder_priority(self, folder_name):
        """Calculate initial match priority based on folder names (Gym specific)."""
        name = unicodedata.normalize('NFC', folder_name).lower()
        if '대회' in name or 'competition' in name:
            return 5
        elif '대련' in name or 'sparring' in name:
            return 4
        elif any(
            tok in name
            for tok in ('기술', 'technique', '발차기', '호신술', '낙법', '시범', '줄넘기', '외발자전거', '캠프')
        ):
            return 3
        elif '체육' in name or 'sports' in name or '종목' in name:
            return 2
        return 1

    def scan_and_learn_keywords(self, ai_ask_fn=None, force_rescan=False):
        """Scan Gym image folders and extract associated keywords via AI learning."""
        current_rules = self.load_smart_rules()
        if force_rescan:
            current_rules = {}
            
        folders = self.get_all_subfolders()
        if not folders:
            return {}
            
        updated = False
        for folder in folders:
            norm_folder = unicodedata.normalize('NFC', folder).strip()
            if (folder in current_rules or norm_folder in current_rules) and not force_rescan:
                continue
                
            priority = self.get_folder_priority(norm_folder)
            keywords = [norm_folder]  # Folder name is always a keyword
            if ',' in norm_folder:
                for part in norm_folder.split(','):
                    p_clean = part.strip()
                    if len(p_clean) >= 2:
                        keywords.append(p_clean)
            
            # 단순 글자 쪼개기(morphological breakdown)는 '음악줄넘기' -> '음악' 등 
            # 치명적인 오작동(음악학원 매칭)을 유발하므로 삭제합니다.
            
            # If AI helper function is provided, fetch richer keyword context
            if ai_ask_fn:
                prompt = (
                    f"당신은 체육관(태권도, 합기도 등) 블로그 마케팅 전문가입니다.\n"
                    f"주어진 폴더 이름: '{norm_folder}'\n"
                    f"이 폴더 이름과 '가장 직접적이고 직관적으로 일치하는' 단어 딱 1개~3개만 추출하세요.\n"
                    f"절대 금지: '뛰기', '점핑', '음악', '학원', '훈련', '수업', '체육관', '스포츠' 처럼 다른 종목과 겹칠 수 있는 단어나 포괄적 명사는 절대 넣지 마세요. 사용자가 정확한 명칭을 쓸 때만 매칭되도록 극도로 보수적으로 뽑으세요.\n"
                    f"[예시 1] 폴더가 '줄넘기'일 경우 -> 줄넘기 (O) / 음악줄넘기, 뛰기, 점핑 (X)\n"
                    f"[예시 2] 폴더가 '호신술'일 경우 -> 호신술, 호신, 셀프디펜스 (O) / 방어, 기술, 실전 (X)\n"
                    f"[예시 3] 폴더가 '발차기'일 경우 -> 발차기, 킥 (O) / 차기, 공격, 다리 (X)\n"
                    f"출력 형식: 다른 설명 없이 콤마(,)로 구분된 1~3개의 단어만 한 줄로 출력하세요."
                )
                try:
                    ai_res = ai_ask_fn(prompt)
                    if ai_res:
                        extracted = [
                            unicodedata.normalize('NFC', kw).strip()
                            for kw in ai_res.split(',')
                            if kw.strip()
                        ]
                        if extracted:
                            keywords.extend(extracted)
                except Exception as e:
                    print(f"AI learning failed for folder '{norm_folder}': {e}")
                    
            # Deduplicate keywords after NFC normalization
            keywords = list(dict.fromkeys(
                unicodedata.normalize('NFC', kw).strip()
                for kw in keywords if kw and kw.strip()
            ))
            
            current_rules[norm_folder] = {
                "keywords": keywords,
                "priority": priority,
                "learned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            updated = True
            
        if updated:
            self.save_smart_rules(current_rules)
            
        return current_rules

    def find_matching_folder(self, text, title=""):
        """Analyze post title & body to select the best matching image folder."""
        print(f"[Step 1] [FolderManager] 스마트 이미지 매칭 수행 (주제: '{title}') (상태: 시도)")
        rules = self.load_smart_rules()
        if rules is None:
            rules = {}
            
        # 모든 하위 폴더를 스캔하여 실제 존재하는 비어있지 않은 폴더 목록 확보 (NFC 키 -> 실제 폴더명)
        all_folders = self.get_all_subfolders()
        valid_folder_map = {}
        for folder in all_folders:
            norm_f = unicodedata.normalize('NFC', folder).strip()
            if self._is_rotation_folder(norm_f):
                continue
            valid_folder_map[norm_f] = folder

        # rules 키도 NFC 기준으로 정리하면서 실제 존재하는 폴더만 후보에 포함
        merged_rules = {}
        for rule_key, rule_val in rules.items():
            norm_rk = unicodedata.normalize('NFC', rule_key).strip()
            if norm_rk in valid_folder_map and isinstance(rule_val, dict):
                merged_rules[norm_rk] = {
                    "keywords": list(rule_val.get("keywords", [])),
                    "priority": self.get_folder_priority(norm_rk)
                }

        for norm_f in valid_folder_map:
            if norm_f not in merged_rules:
                kws = [norm_f]
                if ',' in norm_f:
                    kws.extend([p.strip() for p in norm_f.split(',') if len(p.strip()) >= 2])
                merged_rules[norm_f] = {
                    "keywords": kws,
                    "priority": self.get_folder_priority(norm_f)
                }
            else:
                if norm_f not in merged_rules[norm_f]["keywords"]:
                    merged_rules[norm_f]["keywords"].append(norm_f)
                if ',' in norm_f:
                    for p in norm_f.split(','):
                        p_clean = p.strip()
                        if len(p_clean) >= 2 and p_clean not in merged_rules[norm_f]["keywords"]:
                            merged_rules[norm_f]["keywords"].append(p_clean)
                    
        if not merged_rules:
            print("[Warning] [FolderManager] 매칭할 수 있는 특정 주제 폴더가 없어 기본 폴더 순환으로 전환합니다.")
            return None
            
        best_folder = None
        max_score = -1
        
        # Normalize search inputs to NFC (Standard Korean compatibility)
        norm_title = unicodedata.normalize('NFC', title or '').strip().lower()
        norm_text = unicodedata.normalize('NFC', text or '').strip().lower()
        search_text = f"{norm_title} {norm_text}".strip()
        
        print(f"[DEBUG] [FolderManager] 정규화 검색어: '{search_text}'")
        
        for norm_folder, rule in merged_rules.items():
            score = 0
            # NFC 정규화 + 중복 제거 (macOS NFD/NFC 중복 카운팅 방지)
            dedup_keywords = list(dict.fromkeys(
                unicodedata.normalize('NFC', kw).strip().lower()
                for kw in rule.get("keywords", [])
                if kw and len(unicodedata.normalize('NFC', kw).strip()) >= 2
            ))
            priority = rule.get("priority", 1)
            
            for norm_kw in dedup_keywords:
                if norm_kw in search_text:
                    # Grant higher weight for matching in title
                    title_weight = 3 if norm_kw in norm_title else 1
                    matches_count = search_text.count(norm_kw)
                    score += matches_count * title_weight
                    
            # Boost score based on folder priority
            if score > 0:
                score += priority
                print(f"[DEBUG] [FolderManager] 매칭 후보 폴더: '{norm_folder}' (Score: {score}, Priority: {priority})")
                
            if score > max_score:
                max_score = score
                best_folder = valid_folder_map[norm_folder]
                
        # If no keywords matched, return None so caller rotates default folders
        if max_score <= 0 or not best_folder:
            print(f"[Step 1] [FolderManager] 매칭되는 키워드가 없어 순차 폴더 순환으로 전환 (상태: 실패)")
            return None
            
        print(f"[Step 1] [FolderManager] 스마트 이미지 매칭 결과: 폴더 '{best_folder}' (Score: {max_score}) (상태: 성공)")
        return best_folder 