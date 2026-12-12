import os
import requests
import random
from datetime import datetime
from PIL import Image, ImageEnhance
import urllib.parse

class ImageHandler:
    def __init__(self, pexels_key=None):
        if isinstance(pexels_key, dict):
            self.settings = pexels_key
            self.pexels_key = pexels_key.get("pexels_key")
        else:
            self.settings = None
            self.pexels_key = pexels_key

        # Use writable AppData temp directory so packaged Mac (/Applications) and Windows (Program Files) never fail
        self.base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            from utils.path_utils import get_app_data_dir
            app_temp_root = os.path.join(get_app_data_dir(), "temp")
            self.temp_dir = os.path.join(app_temp_root, "news_poster_temp")
            self.processed_dir = os.path.join(app_temp_root, "news_poster_processed")
        except Exception:
            self.temp_dir = os.path.join(self.base_dir, "modules", "news_poster", "temp_images")
            self.processed_dir = os.path.join(self.base_dir, "modules", "news_poster", "processed_images")

        os.makedirs(self.temp_dir, exist_ok=True)
        os.makedirs(self.processed_dir, exist_ok=True)

    def _translate_to_english_fallback(self, keyword):
        """
        Simple translation mapping for gym-related keywords in case of no heavy translator.
        This provides a basic mapping to ensure clean Pexels search queries.
        """
        translation_map = {
            "소아비만": "childhood obesity children",
            "비만": "obesity weight health",
            "어린이 건강": "children fitness kids health",
            "태권도": "taekwondo martial arts",
            "합기도": "hapkido martial arts self defense",
            "체력 단련": "fitness workout children",
            "다이어트": "diet healthy food exercise",
            "자신감": "children confidence self esteem",
            "성장판": "children growth stretching exercise",
            "인성 교육": "children discipline character education",
            "학교 폭력": "self defense confidence children",
            "집중력": "children studying focus coordination",
            "호신술": "self defense self protection self-defense",
            "스트레칭": "stretching exercise flexibility",
            "유아 체육": "toddler gymnastics physical education kids",
        }
        
        # Fallback simple search if not found in dict
        cleaned = keyword.strip()
        for kor, eng in translation_map.items():
            if kor in cleaned:
                return eng
        
        # Simple character replacements or default search terms
        return "children fitness healthy happy"

    def download_pexels_images(self, keyword, count=5):
        """
        Downloads up to `count` images from Pexels based on the given keyword.
        """
        print(f"[Step] [ImageHandler] Starting image retrieval for keyword: '{keyword}' (Pexels key set: {bool(self.pexels_key)})")
        
        if not self.pexels_key:
            print("[Warning] [ImageHandler] Pexels API Key is missing. Falling back to default library images.")
            return self._get_fallback_images(count)
            
        eng_keyword = self._translate_to_english_fallback(keyword)
        # Force Asian / Korean suffix to fetch localized natural images matching the Korean context
        eng_keyword = f"{eng_keyword} korean"
        print(f"[Step] [ImageHandler] Query translated and targeted to: '{eng_keyword}'")
        
        url = f"https://api.pexels.com/v1/search?query={urllib.parse.quote(eng_keyword)}&per_page={count * 2}"
        headers = {
            "Authorization": self.pexels_key
        }
        
        downloaded_paths = []
        try:
            response = requests.get(url, headers=headers, timeout=10)
            if response.status_code != 200:
                print(f"[Error] [ImageHandler] Pexels API returned status code {response.status_code}. Response: {response.text}")
                return self._get_fallback_images(count)
                
            data = response.json()
            photos = data.get("photos", [])
            
            if not photos:
                print("[Warning] [ImageHandler] No photos found for this keyword. Trying general fitness fallback.")
                # Fallback search
                fallback_url = f"https://api.pexels.com/v1/search?query=children+sports+fitness&per_page={count}"
                response = requests.get(fallback_url, headers=headers, timeout=10)
                if response.status_code == 200:
                    photos = response.json().get("photos", [])

            # Download actual files
            download_count = 0
            for idx, photo in enumerate(photos):
                if download_count >= count:
                    break
                    
                image_url = photo.get("src", {}).get("large") or photo.get("src", {}).get("medium")
                if not image_url:
                    continue
                    
                try:
                    img_data = requests.get(image_url, timeout=10).content
                    filename = f"pexels_{idx}_{random.randint(1000, 9999)}.jpg"
                    filepath = os.path.join(self.temp_dir, filename)
                    
                    with open(filepath, "wb") as handler:
                        handler.write(img_data)
                        
                    downloaded_paths.append(filepath)
                    download_count += 1
                    print(f"[Step] [ImageHandler] Downloaded: {filename} (Success)")
                except Exception as e:
                    print(f"[Error] [ImageHandler] Failed to download image {image_url}: {e}")
                    
        except Exception as ex:
            print(f"[Error] [ImageHandler] Exception during Pexels API request: {ex}")
            return self._get_fallback_images(count)
            
        if not downloaded_paths:
            return self._get_fallback_images(count)
            
        return downloaded_paths

    def _get_fallback_images(self, count=5):
        """
        Creates basic high quality default background images in case Pexels fails.
        """
        print("[Step] [ImageHandler] Utilizing fallback placeholder system images.")
        fallback_paths = []
        # Generate some simple high-quality gradient color solid images as placeholders
        for idx in range(count):
            img = Image.new("RGB", (800, 600), color=(
                random.randint(220, 255),
                random.randint(235, 255),
                random.randint(220, 255)
            ))
            filename = f"fallback_{idx}_{random.randint(1000, 9999)}.jpg"
            filepath = os.path.join(self.temp_dir, filename)
            img.save(filepath, "JPEG")
            fallback_paths.append(filepath)
        return fallback_paths

    def process_and_watermark(self, image_paths, logo_path=None):
        """
        Applies watermark (logo) at the bottom right corner with transparency,
        performs subtle adjustments (slight rotation, slight contrast enhancement)
        to make each image unique, without mirroring.
        """
        print(f"[Step] [ImageHandler] Starting watermark & processing pipeline (Logo: {logo_path})")
        
        # Ensure image_paths is a list of image files, copying video files directly
        import shutil
        valid_image_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
        video_exts = {".mp4", ".mov", ".avi", ".mkv", ".webm"}

        if isinstance(image_paths, str):
            if os.path.isdir(image_paths):
                print(f"[Step] [ImageHandler] Input is a directory: {image_paths}")
                files = []
                for f in sorted(os.listdir(image_paths)):
                    if f.startswith("."):
                        continue
                    full_path = os.path.join(image_paths, f)
                    if os.path.isfile(full_path):
                        ext = os.path.splitext(f)[1].lower()
                        if ext in valid_image_exts:
                            files.append(full_path)
                        else:
                            # Copy non-image files (like videos) directly to processed_dir
                            out_path = os.path.join(self.processed_dir, f)
                            try:
                                shutil.copy2(full_path, out_path)
                                print(f"[Step] [ImageHandler] Copied non-image file: {f}")
                            except Exception as e:
                                print(f"[Error] [ImageHandler] Failed to copy {f}: {e}")
                image_paths = files
            elif os.path.isfile(image_paths):
                ext = os.path.splitext(image_paths)[1].lower()
                if ext in video_exts:
                    out_path = os.path.join(self.processed_dir, os.path.basename(image_paths))
                    try:
                        shutil.copy2(image_paths, out_path)
                        print(f"[Step] [ImageHandler] Copied video file: {os.path.basename(image_paths)}")
                    except Exception as e:
                        print(f"[Error] [ImageHandler] Failed to copy {os.path.basename(image_paths)}: {e}")
                    image_paths = []
                else:
                    image_paths = [image_paths]
            else:
                image_paths = []
        elif isinstance(image_paths, (list, tuple)):
            files = []
            for full_path in image_paths:
                if not full_path or not isinstance(full_path, str):
                    continue
                fname = os.path.basename(full_path)
                if fname.startswith(".") or not os.path.isfile(full_path):
                    continue
                ext = os.path.splitext(fname)[1].lower()
                if ext in valid_image_exts:
                    files.append(full_path)
                elif ext in video_exts:
                    out_path = os.path.join(self.processed_dir, fname)
                    try:
                        shutil.copy2(full_path, out_path)
                        print(f"[Step] [ImageHandler] Copied non-image file: {fname}")
                    except Exception as e:
                        print(f"[Error] [ImageHandler] Failed to copy {fname}: {e}")
            image_paths = files
        else:
            image_paths = []

        # 1. Load user settings to override logo path, get watermark size and GPS
        import json
        import unicodedata
        import subprocess
        import sys
        
        user_settings = {}
        settings_path = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-ide", "config", "user_settings.txt")

        try:
            from utils.path_utils import get_user_settings_path, get_app_data_dir
            u_path = get_user_settings_path()
            settings_path = u_path if os.path.exists(u_path) else os.path.join(get_app_data_dir(), 'config', 'user_settings.txt')
        except Exception:
            pass

        if os.path.exists(settings_path):
            try:
                with open(settings_path, 'r', encoding='utf-8') as f:
                    user_settings = json.load(f)
            except Exception:
                pass

        def _resolve_existing_path(raw_path: str):
            if not raw_path:
                return None
            for cand in (raw_path, unicodedata.normalize('NFC', raw_path), unicodedata.normalize('NFD', raw_path)):
                if cand and os.path.exists(cand):
                    return cand
            return None

        user_watermark_path = user_settings.get("watermark_path", "")
        resolved_user_wm = _resolve_existing_path(user_watermark_path)
        resolved_arg_wm = _resolve_existing_path(logo_path)
        logo_path = resolved_user_wm or resolved_arg_wm

        if not logo_path:
            # Check Desktop/엠블럼 first, then legacy Desktop/체육관엠블럼 (NFC/NFD safe)
            desktop_dirs = [
                os.path.join(os.path.expanduser("~"), "Desktop", "엠블럼"),
                os.path.join(os.path.expanduser("~"), "Desktop", "체육관엠블럼"),
            ]
            possible_logos = ["라이온 마크.png", "엠블럼.png", "라이온체육관(all).png", "사자만.png"]

            resolved_logo = None
            for d_raw in desktop_dirs:
                d_path = _resolve_existing_path(d_raw)
                if not d_path:
                    continue
                for p_logo in possible_logos:
                    hit = _resolve_existing_path(os.path.join(d_path, p_logo))
                    if hit:
                        resolved_logo = hit
                        break
                if resolved_logo:
                    break

            logo_path = resolved_logo
            
        processed_paths = []
        
        logo_im = None
        if logo_path and os.path.exists(logo_path):
            try:
                logo_im = Image.open(logo_path).convert("RGBA")
                print(f"[Step] [ImageHandler] Logo loaded successfully: {os.path.basename(logo_path)}")
            except Exception as e:
                print(f"[Error] [ImageHandler] Failed to load logo {logo_path}: {e}")

        for idx, img_path in enumerate(image_paths):
            try:
                # 1. Open background image
                bg_im = Image.open(img_path).convert("RGBA")
                
                # 2. Make subtle continuous changes (Micro-rotation, random crop, micro color jitter)
                angle = random.choice([-1, 1]) * round(random.uniform(0.6, 2.2), 2)
                bg_im = bg_im.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
                
                # Crop slightly to eliminate rotation borders and create subtle dimension variance
                w, h = bg_im.size
                crop_ratio = random.uniform(0.028, 0.042)
                border = max(1, int(min(w, h) * crop_ratio))
                if w > border * 2 and h > border * 2:
                    bg_im = bg_im.crop((border, border, w - border, h - border))
                
                # Subtle continuous contrast / brightness / color adjustment (±3%)
                bg_im = ImageEnhance.Contrast(bg_im).enhance(round(random.uniform(0.97, 1.03), 3))
                bg_im = ImageEnhance.Brightness(bg_im).enhance(round(random.uniform(0.97, 1.03), 3))
                bg_im = ImageEnhance.Color(bg_im).enhance(round(random.uniform(0.97, 1.03), 3))
                
                # 3. Apply Watermark Logo (Bottom Right)
                if logo_im:
                    bg_w, bg_h = bg_im.size
                    logo_w, logo_h = logo_im.size
                    
                    # Compute watermark size dynamically from user_settings (default 10%)
                    try:
                        watermark_percent = float(user_settings.get("watermark_size_percent", "10")) / 100.0
                    except:
                        watermark_percent = 0.10
                        
                    print(f"[Step 3] [ImageHandler] 워터마크 {int(watermark_percent*100)}% 동적 리사이징 (상태: 시도)")
                    
                    target_w = int(bg_w * watermark_percent)
                    
                    # Maintain logo's original aspect ratio
                    aspect_ratio = logo_h / float(logo_w)
                    target_h = int(target_w * aspect_ratio)
                    
                    # Safety check for extremely small backgrounds
                    if target_w < 50:
                        target_w = 50
                        target_h = int(target_w * aspect_ratio)
                    
                    resized_logo = logo_im.resize((target_w, target_h), Image.Resampling.LANCZOS)
                    
                    # Apply transparency (alpha channel override for subtle watermark)
                    alpha = resized_logo.split()[3]
                    alpha = ImageEnhance.Brightness(alpha).enhance(0.65) # 65% opacity
                    resized_logo.putalpha(alpha)
                    
                    # Compute position using 3% dynamic margin based on background size
                    margin_x = int(bg_w * 0.03)
                    margin_y = int(bg_h * 0.03)
                    pos_x = bg_w - target_w - margin_x
                    pos_y = bg_h - target_h - margin_y
                    
                    # Paste logo
                    watermark_layer = Image.new("RGBA", bg_im.size, (0, 0, 0, 0))
                    watermark_layer.paste(resized_logo, (pos_x, pos_y))
                    bg_im = Image.alpha_composite(bg_im, watermark_layer)
                    print(f"[Step 3] [ImageHandler] 워터마크 {int(watermark_percent*100)}% 동적 리사이징 및 3% 동적 여백 합성 적용 (상태: 성공)")
                
                # 4. Save processed image as JPEG with randomized quality & native GPS/DateTime EXIF
                final_im = bg_im.convert("RGB")
                out_filename = f"processed_{idx}_{random.randint(100,999)}.jpg"
                out_path = os.path.join(self.processed_dir, out_filename)
                
                gym_gps = user_settings.get("gym_gps_coords", "").strip()
                exif_bytes = self._build_exif_bytes(gym_gps)
                jpeg_quality = random.randint(88, 94)

                # Safe save with randomized quality and EXIF metadata
                if exif_bytes:
                    final_im.save(out_path, "JPEG", quality=jpeg_quality, exif=exif_bytes)
                else:
                    final_im.save(out_path, "JPEG", quality=jpeg_quality)
                    
                processed_paths.append(out_path)
                print(f"[Step] [ImageHandler] Processed image saved: {out_filename}")
                
            except Exception as ex:
                print(f"[Error] [ImageHandler] Error processing image {img_path}: {ex}")
                # Fallback to copy original if processing fails
                try:
                    out_filename = f"failed_fallback_{idx}.jpg"
                    out_path = os.path.join(self.processed_dir, out_filename)
                    Image.open(img_path).convert("RGB").save(out_path, "JPEG")
                    processed_paths.append(out_path)
                except:
                    pass
                    
        return self.processed_dir

    def _build_exif_bytes(self, gym_gps: str = "") -> bytes:
        """Build JPEG EXIF bytes (DateTime + optional GPS) using piexif if present or native Pillow fallback."""
        now_str = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
        target_lat = None
        target_lng = None
        if gym_gps:
            try:
                lat_str, lng_str = gym_gps.replace(" ", "").split(",")
                target_lat = float(lat_str)
                target_lng = float(lng_str)
            except Exception as e:
                print(f"[Warning] [ImageHandler] GPS 좌표 파싱 오류({gym_gps}): {e}")

        # 1순위: piexif가 설치된 환경이면 piexif로 직렬화 (빌드 앱에서 pip install 시도 금지)
        try:
            import piexif
        except ImportError:
            piexif = None

        if piexif is not None:
            try:
                exif_dict = {
                    "0th": {piexif.ImageIFD.DateTime: now_str.encode("ascii")},
                    "Exif": {piexif.ExifIFD.DateTimeOriginal: now_str.encode("ascii")},
                }
                if target_lat is not None and target_lng is not None:
                    def to_deg(value, loc):
                        loc_value = loc[0] if value < 0 else loc[1]
                        value = abs(value)
                        d = int(value)
                        m = int((value - d) * 60)
                        s = round((value - d - m / 60) * 3600 * 100)
                        return ((d, 1), (m, 1), (s, 100)), loc_value

                    lat_deg, lat_ref = to_deg(target_lat, ["S", "N"])
                    lng_deg, lng_ref = to_deg(target_lng, ["W", "E"])
                    exif_dict["GPS"] = {
                        piexif.GPSIFD.GPSLatitudeRef: lat_ref,
                        piexif.GPSIFD.GPSLatitude: lat_deg,
                        piexif.GPSIFD.GPSLongitudeRef: lng_ref,
                        piexif.GPSIFD.GPSLongitude: lng_deg,
                        piexif.GPSIFD.GPSAltitudeRef: 0,
                        piexif.GPSIFD.GPSAltitude: (50, 1),
                    }
                    print(f"[Step 4] [ImageHandler] GPS+촬영일시 EXIF 생성 성공 (piexif, {gym_gps})")
                return piexif.dump(exif_dict)
            except Exception as e:
                print(f"[Warning] [ImageHandler] piexif EXIF 생성 오류 — Pillow 네이티브로 전환: {e}")

        # 2순위: Pillow 네이티브 EXIF (piexif 없는 빌드 앱 포함 100% 동작)
        try:
            exif = Image.Exif()
            exif[306] = now_str     # DateTime
            exif[36867] = now_str   # DateTimeOriginal
            if target_lat is not None and target_lng is not None:
                def to_dms_floats(value, loc):
                    loc_value = loc[0] if value < 0 else loc[1]
                    value = abs(value)
                    d = int(value)
                    m = int((value - d) * 60)
                    s = round((value - d - m / 60.0) * 3600.0, 2)
                    return (float(d), float(m), s), loc_value

                lat_deg, lat_ref = to_dms_floats(target_lat, ["S", "N"])
                lng_deg, lng_ref = to_dms_floats(target_lng, ["W", "E"])
                exif[0x8825] = {
                    1: lat_ref,
                    2: lat_deg,
                    3: lng_ref,
                    4: lng_deg,
                    5: 0,
                    6: 50.0,
                }
                print(f"[Step 4] [ImageHandler] GPS+촬영일시 EXIF 생성 성공 (Pillow 네이티브, {gym_gps})")
            return exif.tobytes()
        except Exception as e:
            print(f"[Warning] [ImageHandler] Pillow 네이티브 EXIF 생성 오류: {e}")
            return b""

    def cleanup(self):
        """
        Deletes all files in temp_images and processed_images.
        """
        print("[Step] [ImageHandler] Starting clean-up of temporary image folders.")
        for folder in [self.temp_dir, self.processed_dir]:
            if os.path.exists(folder):
                for filename in os.listdir(folder):
                    file_path = os.path.join(folder, filename)
                    try:
                        if os.path.isfile(file_path):
                            os.unlink(file_path)
                    except Exception as e:
                        print(f"[Error] [ImageHandler] Failed to delete {file_path}: {e}")
        print("[Step] [ImageHandler] Clean-up completed successfully.")
