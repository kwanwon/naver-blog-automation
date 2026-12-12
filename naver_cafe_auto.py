import time
import os
import traceback
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
# pyperclip은 clipboard_helper에서 관리 (빌드 호환성을 위해 상단 import 제거)
from selenium.webdriver.common.action_chains import ActionChains

class NaverCafeAutomation:
    def __init__(self, driver):
        self.driver = driver
        
    def _intercept_file_input(self):
        """input[type=file]의 click()을 가로채서 Finder가 열리지 않게 설정"""
        self.driver.execute_script("""
            window.__fileInputIntercepted = null;
            var origClick = HTMLInputElement.prototype.click;
            window.__origInputClick = origClick;
            HTMLInputElement.prototype.click = function() {
                if (this.type === 'file') {
                    window.__fileInputIntercepted = this;
                    return;
                }
                return origClick.apply(this, arguments);
            };
        """)

    def _get_intercepted_input(self, max_wait=10):
        """가로챈 input[type=file] 요소를 가져오고 원래 click 복원"""
        file_input = None
        for _ in range(max_wait):
            file_input = self.driver.execute_script("""
                var el = window.__fileInputIntercepted;
                if (el && !el.parentNode) {
                    document.body.appendChild(el);
                }
                return el;
            """)
            if file_input:
                break
            import time
            time.sleep(0.3)
        self.driver.execute_script("""
            if (window.__origInputClick) {
                HTMLInputElement.prototype.click = window.__origInputClick;
            }
        """)
        return file_input

    def _send_file_to_input(self, file_input, file_path):
        """input[type=file]에 파일 경로를 send_keys로 전달"""
        self.driver.execute_script("""
            var el = arguments[0];
            if (!el.parentNode) {
                document.body.appendChild(el);
            }
            el.style.display = 'block';
            el.style.visibility = 'visible';
            el.style.opacity = '1';
            el.style.width = '1px';
            el.style.height = '1px';
            el.style.position = 'absolute';
            el.style.top = '0';
            el.style.left = '0';
        """, file_input)
        import time
        time.sleep(0.1)
        file_input.send_keys(file_path)
        
    def _apply_center_alignment(self):
        """스마트에디터 ONE 본문 전체 가운데 정렬 적용"""
        try:
            # 1. 툴바 정렬 드롭다운 열기
            align_button_found = False
            align_selectors = [
                "button.se-toolbar-align",
                "button[data-name='align']",
                "button[title*='정렬']",
                "button[aria-label*='정렬']",
                "button.se-align-toolbar-button",
                "button.se-toolbar-option-align-justify-button",
                "button.se-toolbar-option-align-left-button",
                "button.se-toolbar-option-align-center-button"
            ]
            
            for selector in align_selectors:
                try:
                    btns = self.driver.find_elements(By.CSS_SELECTOR, selector)
                    for btn in btns:
                        if btn.is_displayed():
                            btn.click()
                            align_button_found = True
                            print(f"✅ 정렬 버튼 클릭 성공: {selector}")
                            break
                except:
                    continue
                if align_button_found:
                    break
                    
            if not align_button_found:
                align_button_found = self.driver.execute_script("""
                    const buttons = document.querySelectorAll('button');
                    for (const btn of buttons) {
                        if ((btn.title && btn.title.includes('정렬')) || 
                            (btn.getAttribute('data-name') === 'align') ||
                            (btn.innerText && btn.innerText.includes('정렬'))) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                """)
            time.sleep(0.4)
            
            # 2. 가운데 정렬 옵션 클릭
            align_center_clicked = False
            center_selectors = [
                ".se-toolbar-option-align-center-button", 
                "button[data-value='center']",
                "button.se-toolbar-option-icon-button[data-value='center']",
                "button.__se-sentry.se-toolbar-option-icon-button.se-toolbar-option-align-center-button",
                "button[title*='가운데']", 
                "button[aria-label*='가운데']",
                "ul.se-toolbar-align-list button",
                "ul[class*='align'] li:nth-child(2) button"
            ]
            for selector in center_selectors:
                try:
                    opts = self.driver.find_elements(By.CSS_SELECTOR, selector)
                    for opt in opts:
                        if opt.is_displayed():
                            opt.click()
                            align_center_clicked = True
                            print(f"✅ 가운데 정렬 옵션 선택 완료: {selector}")
                            break
                except:
                    continue
                if align_center_clicked:
                    break
                    
            if not align_center_clicked:
                align_center_clicked = self.driver.execute_script("""
                    const centerButtons = document.querySelectorAll('.se-toolbar-option-align-center-button, button[data-value="center"]');
                    for (const btn of centerButtons) {
                        if (btn.offsetParent !== null) {
                            btn.click();
                            return true;
                        }
                    }
                    const allButtons = document.querySelectorAll('button');
                    for (const btn of allButtons) {
                        if (btn.getAttribute('data-value') === 'center' || 
                            (btn.title && (btn.title.includes('가운데') || btn.title.toLowerCase().includes('center'))) ||
                            (btn.getAttribute('aria-label') && (btn.getAttribute('aria-label').includes('가운데') || btn.getAttribute('aria-label').toLowerCase().includes('center')))) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                """)
                
            # 3. DOM 단에서도 확실하게 모든 paragraph에 center 클래스 및 스타일 부여
            self.driver.execute_script("""
                const editor = document.querySelector('.se-main-container, .se-content, [contenteditable="true"]');
                if (editor) {
                    const paragraphs = editor.querySelectorAll('.se-text-paragraph, p');
                    paragraphs.forEach(p => {
                        p.classList.remove('se-text-paragraph-align-left', 'se-text-paragraph-align-justify', 'se-text-paragraph-align-right');
                        p.classList.add('se-text-paragraph-align-center');
                        p.style.setProperty('text-align', 'center', 'important');
                    });
                }
            """)
            time.sleep(0.3)
        except Exception as e:
            print(f"⚠️ 가운데 정렬 적용 중 오류: {e}")

    def _apply_font_size(self, size: int = 19) -> bool:
        """Apply font size (e.g. 19px / fs19) via SmartEditor ONE toolbar dropdown."""
        size_token = f"fs{size}"
        size_str = str(size)
        try:
            print(f"[Step 1] [NaverCafeAuto] 글자 크기 {size}px 툴바 드롭다운 열기 (상태: 시도)")
            dropdown_opened = False
            dropdown_selectors = [
                "button.se-font-size-code-toolbar-button",
                "button[data-name='font-size']",
                "button[data-type='label-select'][data-name='font-size']",
                "button.se-toolbar-button[title*='글자 크기']",
                "button[aria-label*='글자 크기']",
            ]
            for selector in dropdown_selectors:
                try:
                    for el in self.driver.find_elements(By.CSS_SELECTOR, selector):
                        if el.is_displayed():
                            el.click()
                            dropdown_opened = True
                            print(f"[Step 1] [NaverCafeAuto] 글자 크기 드롭다운 클릭 (상태: 성공 - {selector})")
                            break
                    if dropdown_opened:
                        break
                except Exception:
                    continue

            if not dropdown_opened:
                dropdown_opened = bool(self.driver.execute_script("""
                    const toolbar = document.querySelector('.se-toolbar') || document;
                    const btns = toolbar.querySelectorAll('button');
                    for (const btn of btns) {
                        const rect = btn.getBoundingClientRect();
                        if (rect.width <= 0 || rect.height <= 0) continue;
                        const name = btn.getAttribute('data-name') || '';
                        const cls = btn.className || '';
                        const title = btn.title || '';
                        const aria = btn.getAttribute('aria-label') || '';
                        const text = (btn.innerText || '').trim();
                        if (name === 'font-size' || cls.includes('font-size') ||
                            title.includes('글자 크기') || aria.includes('글자 크기') || text.includes('글자 크기')) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                """))
                if dropdown_opened:
                    print("[Step 1] [NaverCafeAuto] 글자 크기 드롭다운 JS 클릭 (상태: 성공)")

            if not dropdown_opened:
                print("[Step 1] [NaverCafeAuto] 글자 크기 드롭다운 버튼 탐색 (상태: 실패)")
                return False

            time.sleep(0.3)

            print(f"[Step 2] [NaverCafeAuto] 글자 크기 {size}px({size_token}) 옵션 선택 (상태: 시도)")
            option_clicked = False
            option_selectors = [
                f"button.se-toolbar-option-font-size-code-{size_token}-button",
                f"button[data-value='{size_token}']",
                f"button[data-value='{size_str}']",
                ".se-toolbar-option-font-size-code-button",
                "ul[class*='font-size'] button",
                ".se-toolbar-option-text-button",
            ]
            for selector in option_selectors:
                try:
                    for el in self.driver.find_elements(By.CSS_SELECTOR, selector):
                        if not el.is_displayed():
                            continue
                        val = (el.get_attribute("data-value") or "").strip().lower()
                        cls = (el.get_attribute("class") or "").lower()
                        txt = (el.text or "").strip().lower()
                        is_match = (
                            val in (size_token, size_str)
                            or size_token in cls
                            or txt in (size_str, f"{size_str}px")
                        )
                        if is_match:
                            el.click()
                            option_clicked = True
                            print(f"[Step 2] [NaverCafeAuto] {size}px 옵션 클릭 (상태: 성공 - {selector})")
                            break
                    if option_clicked:
                        break
                except Exception:
                    continue

            if not option_clicked:
                option_clicked = bool(self.driver.execute_script("""
                    const targetToken = arguments[0];
                    const targetStr = arguments[1];
                    const btns = document.querySelectorAll('button');
                    for (const btn of btns) {
                        const rect = btn.getBoundingClientRect();
                        if (rect.width <= 0 || rect.height <= 0) continue;
                        const val = (btn.getAttribute('data-value') || '').trim().toLowerCase();
                        const cls = (btn.className || '').toLowerCase();
                        const txt = (btn.innerText || '').trim().toLowerCase();
                        if (val === targetToken || val === targetStr || cls.includes(targetToken) ||
                            txt === targetStr || txt === targetStr + 'px') {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                """, size_token, size_str))
                if option_clicked:
                    print(f"[Step 2] [NaverCafeAuto] {size}px 옵션 JS 클릭 (상태: 성공)")

            if not option_clicked:
                print(f"[Step 2] [NaverCafeAuto] {size}px 옵션 선택 (상태: 실패)")
                return False

            time.sleep(0.2)
            return True
        except Exception as e:
            print(f"[Step 2] [NaverCafeAuto] 글자 크기 {size}px 적용 예외 (상태: 실패) - {e}")
            return False

    def _select_all_editor_paragraphs(self) -> bool:
        """Select all editor body paragraphs safely via DOM Range without touching the title field."""
        try:
            print("[Step 3] [NaverCafeAuto] 본문 문단 DOM Range 전체 선택 (상태: 시도)")
            selected = bool(self.driver.execute_script("""
                const editor = document.querySelector('.se-main-container, .se-content, [contenteditable="true"]');
                if (!editor) return false;
                const paragraphs = editor.querySelectorAll('.se-text-paragraph, p');
                if (!paragraphs || paragraphs.length === 0) return false;
                const firstP = paragraphs[0];
                const lastP = paragraphs[paragraphs.length - 1];
                const range = document.createRange();
                range.setStart(firstP, 0);
                range.setEnd(lastP, lastP.childNodes ? lastP.childNodes.length : 0);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                editor.focus();
                document.dispatchEvent(new Event('selectionchange'));
                return true;
            """))
            if selected:
                time.sleep(0.2)
                print("[Step 3] [NaverCafeAuto] 본문 문단 DOM Range 전체 선택 (상태: 성공)")
            else:
                print("[Step 3] [NaverCafeAuto] 본문 문단 DOM Range 전체 선택 (상태: 실패)")
            return selected
        except Exception as e:
            print(f"[Step 3] [NaverCafeAuto] 본문 문단 전체 선택 예외 (상태: 실패) - {e}")
            return False

    def _move_cursor_to_end_of_editor(self):
        """에디터 본문의 맨 마지막으로 커서를 이동하여 이미지가 글 맨 밑에 들어가도록 보장"""
        try:
            import platform
            modifier = Keys.COMMAND if platform.system() == "Darwin" else Keys.CONTROL
            end_arrow = Keys.ARROW_DOWN if platform.system() == "Darwin" else Keys.END
            
            # 1. JS로 마지막 문단 끝으로 커서 이동
            self.driver.execute_script("""
                const editor = document.querySelector('.se-main-container') || 
                               document.querySelector('.se-content') || 
                               document.querySelector('[contenteditable="true"]');
                if (editor) {
                    const paragraphs = editor.querySelectorAll('.se-text-paragraph, p');
                    if (paragraphs.length > 0) {
                        const lastP = paragraphs[paragraphs.length - 1];
                        const range = document.createRange();
                        const sel = window.getSelection();
                        range.selectNodeContents(lastP);
                        range.collapse(false);
                        sel.removeAllRanges();
                        sel.addRange(range);
                        lastP.focus();
                    }
                }
            """)
            time.sleep(0.3)
            
            # 2. 키보드 액션으로 맨 밑 줄로 이동 후 줄바꿈(엔터) 추가
            ActionChains(self.driver).key_down(modifier).send_keys(end_arrow).key_up(modifier).perform()
            time.sleep(0.2)
            ActionChains(self.driver).send_keys(Keys.ENTER).perform()
            time.sleep(0.3)
            print("✅ 에디터 본문 맨 마지막으로 커서 이동 완료 (사진을 글 하단에 배치)")
        except Exception as e:
            print(f"⚠️ 커서 맨 끝 이동 중 오류: {e}")

    def _is_valid_submit_candidate(self, el) -> bool:
        """Accept only visible exact '등록' submit controls (reject temp save or target='_blank' external links)."""
        try:
            if not el.is_displayed():
                return False
            btn_text = " ".join((el.text or "").split()).strip()
            if btn_text != "등록":
                return False
            target = (el.get_attribute("target") or "").strip().lower()
            if target == "_blank":
                return False
            href = (el.get_attribute("href") or "").strip().lower()
            if href and href not in ("#", "") and not href.startswith("javascript"):
                return False
            return True
        except Exception:
            return False

    def _close_stray_tabs(self, keep_handle: str):
        """Close any unintended tabs opened during submit clicking and restore focus."""
        try:
            handles = list(self.driver.window_handles)
            if len(handles) <= 1 or keep_handle not in handles:
                return
            for h in handles:
                if h != keep_handle:
                    try:
                        self.driver.switch_to.window(h)
                        self.driver.close()
                    except Exception:
                        pass
            self.driver.switch_to.window(keep_handle)
        except Exception:
            pass

    def post_to_cafe(self, cafe_url: str, menu_id: str, title: str, content: str, image_paths: list = None):
        """
        네이버 카페에 글을 게시합니다. (이미지가 10장 초과 시 자동 분할 포스팅 지원)
        """
        if not image_paths or len(image_paths) <= 10:
            return self._do_single_post(cafe_url, menu_id, title, content, image_paths)
            
        print(f"ℹ️ 업로드할 이미지가 {len(image_paths)}장입니다. 10장 단위로 분할하여 포스팅합니다.")
        chunk_size = 10
        chunks = [image_paths[i:i + chunk_size] for i in range(0, len(image_paths), chunk_size)]
        total_chunks = len(chunks)
        
        success = True
        for idx, chunk in enumerate(chunks):
            if total_chunks > 1:
                current_title = f"{title} ({idx+1}/{total_chunks})"
                current_content = content if idx == 0 else "이전 게시글에 이어지는 사진입니다. 😊"
            else:
                current_title = title
                current_content = content
            
            print(f"🚀 [Cafe] 파트 {idx+1}/{total_chunks} 포스팅 중... (이미지 {len(chunk)}장)")
            res = self._do_single_post(cafe_url, menu_id, current_title, current_content, chunk)
            if not res:
                print(f"❌ [Cafe] 파트 {idx+1} 포스팅 실패.")
                success = False
                break
                
            if idx < len(chunks) - 1:
                print("⏳ 연속 포스팅 방지를 위해 10초 대기...")
                time.sleep(10)
                
        return success

    def _do_single_post(self, cafe_url: str, menu_id: str, title: str, content: str, image_paths: list = None):
        try:
            import platform
            modifier = Keys.COMMAND if platform.system() == "Darwin" else Keys.CONTROL
            
            # 0. clubid 추출
            club_id = self._get_club_id(cafe_url)
            if not club_id:
                print("❌ 카페 ID(clubid)를 찾을 수 없습니다.")
                return False

            # 1. 카페 글쓰기 페이지로 직접 이동
            write_url = f"https://cafe.naver.com/ca-fe/cafes/{club_id}/menus/{menu_id}/articles/write"
            print(f"🌐 카페 글쓰기 페이지로 이동 중: {write_url}")
            self.driver.get(write_url)
            time.sleep(5)
            
            if "ca-fe" not in write_url:
                try:
                    if "cafe_main" in self.driver.page_source:
                        self.driver.switch_to.frame("cafe_main")
                        print("🔲 cafe_main 프레임 전환 완료 (구버전)")
                except:
                    pass
            
            # 2. 제목 입력
            print("⌨️ 제목 입력 중...")
            title_input = None
            try:
                title_input = WebDriverWait(self.driver, 15).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, "textarea.Editor_title__textarea, input.input_title, textarea.textarea_input"))
                )
                title_input.click()
                time.sleep(0.5)
                self.driver.execute_script("arguments[0].value = arguments[1]; arguments[0].dispatchEvent(new Event('input', { bubbles: true }));", title_input, title)
                title_input.send_keys(Keys.SPACE)
                title_input.send_keys(Keys.BACKSPACE)
            except Exception as e:
                print(f"⚠️ 제목 JS 입력 실패, 일반 입력 시도: {e}")
                if title_input is None:
                    try:
                        title_input = WebDriverWait(self.driver, 10).until(
                            EC.presence_of_element_located((
                                By.CSS_SELECTOR,
                                "textarea.Editor_title__textarea, input.input_title, textarea.textarea_input, textarea[placeholder*='제목'], input[placeholder*='제목']"
                            ))
                        )
                    except Exception as find_err:
                        print(f"❌ [CafeTitle] 제목 입력창을 찾지 못했습니다: {find_err}")
                        raise
                title_input.click()
                time.sleep(0.3)
                title_input.send_keys(title)
            time.sleep(1)
            
            # 3. 내용 입력
            print("⌨️ 내용 입력 중...")
            
            # 에디터 영역 찾기
            editor_selectors = [
                ".se-component-content .se-text-paragraph",
                ".se-content",
                ".Editor_content__container", 
                ".se-viewer",
                "[contenteditable='true']",
                ".se-text-paragraph"
            ]
            
            editor_area = None
            for selector in editor_selectors:
                try:
                    editor_area = WebDriverWait(self.driver, 5).until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, selector))
                    )
                    if editor_area:
                        print(f"✅ 에디터 발견: {selector}")
                        break
                except:
                    continue
            
            if not editor_area:
                print("❌ 에디터 영역을 찾을 수 없습니다.")
                return False
            
            # 에디터 클릭 및 포커스
            editor_area.click()
            time.sleep(0.5)
            
            # 기존 내용 삭제 (OS별 단축키 대응)
            ActionChains(self.driver).key_down(modifier).send_keys('a').key_up(modifier).send_keys(Keys.BACKSPACE).perform()
            time.sleep(0.3)
            
            # 글 작성 전 미리 가운데 정렬 및 글자 크기 19px 적용
            self._apply_center_alignment()
            self._apply_font_size(19)
            time.sleep(0.3)
            
            # === send_keys 분할 본문 전체 입력 ===
            print("⌨️ 본문 내용 전체 입력 시작...")
            insert_success = False
            
            try:
                editor_area.click()
                time.sleep(0.3)
                
                lines = content.split('\n')
                total_lines = len(lines)
                
                for i, line in enumerate(lines):
                    if i % 10 == 0:
                        print(f"  📝 입력 중... {i}/{total_lines}줄")
                    
                    if line.strip():
                        chunks = [line[j:j+300] for j in range(0, len(line), 300)]
                        for chunk in chunks:
                            ActionChains(self.driver).send_keys(chunk).perform()
                            time.sleep(0.02)
                    
                    if i < len(lines) - 1:
                        ActionChains(self.driver).send_keys(Keys.ENTER).perform()
                        time.sleep(0.01)
                
                # 본문 입력 완료 후 마지막 줄 밑으로 엔터 1회 추가
                ActionChains(self.driver).send_keys(Keys.ENTER).perform()
                time.sleep(0.5)
                
                editor_text = editor_area.text.strip() if editor_area.text else ""
                if len(editor_text) >= len(content) * 0.2 or len(editor_text) > 0:
                    insert_success = True
                    print(f"✅ 본문 전체 입력 완료 ({len(editor_text)}자 / 원본 {len(content)}자)")
            except Exception as e:
                print(f"❌ send_keys 입력 오류: {e}")
                import traceback
                traceback.print_exc()
            
            if not insert_success:
                print("❌ 내용 입력 실패 - 포스팅 중단")
                return False

            # 🌟 본문 전체 문단 선택 후 스마트에디터 19px 일괄 확정 (줄바꿈 초기화 방어)
            if self._select_all_editor_paragraphs():
                self._apply_font_size(19)
            
            # 🌟 [핵심] 전체 선택(Cmd+A)을 하지 않고 DOM 단에서 모든 문단에 가운데 정렬 클래스/스타일 적용
            self.driver.execute_script("""
                const editor = document.querySelector('.se-main-container, .se-content, [contenteditable="true"]');
                if (editor) {
                    const paragraphs = editor.querySelectorAll('.se-text-paragraph, p');
                    paragraphs.forEach(p => {
                        p.classList.remove('se-text-paragraph-align-left', 'se-text-paragraph-align-justify', 'se-text-paragraph-align-right');
                        p.classList.add('se-text-paragraph-align-center');
                        p.style.setProperty('text-align', 'center', 'important');
                    });
                }
            """)
            time.sleep(0.3)
            
            # 🌟 [핵심] 글 맨 마지막 문단을 마우스로 직접 클릭하고 엔터 입력 (사진을 무조건 글 하단에 배치)
            try:
                paragraphs = self.driver.find_elements(By.CSS_SELECTOR, ".se-text-paragraph")
                if paragraphs:
                    last_p = paragraphs[-1]
                    ActionChains(self.driver).move_to_element(last_p).click().send_keys(Keys.END).send_keys(Keys.ENTER).perform()
                    print("✅ 마지막 문단으로 마우스 포커스 및 엔터 완료 (사진은 글 맨 아래에 배치)")
                    time.sleep(0.5)
            except Exception as move_err:
                print(f"⚠️ 마지막 문단 포커스 중 예외: {move_err}")
                self._move_cursor_to_end_of_editor()
                time.sleep(0.5)
            
            time.sleep(1)
            
            # 3.5 이미지 업로드 (이미지 경로가 있는 경우)
            if image_paths and len(image_paths) > 0:
                print(f"🖼️ 이미지 업로드 중 ({len(image_paths)}개)...")
                try:
                    # 1. 가로채기 설정 (Finder 열림 방지)
                    self._intercept_file_input()
                    
                    # 2. 사진 버튼 클릭 (시스템 창 열리지 않고 가로채짐)
                    print("ℹ️ 사진 버튼 클릭 (Finder 없이 모드 시도)...")
                    try:
                        img_btn = self.driver.find_element(By.CSS_SELECTOR, "button.se-image-toolbar-button, button[title*='사진'], .Editor_footer__button_image button")
                        img_btn.click()
                    except:
                        self.driver.execute_script("document.querySelector('button.se-image-toolbar-button, button[title*=\"사진\"], .Editor_footer__button_image button')?.click();")
                    time.sleep(0.5)
                    
                    # 3. 가로챈 input 획득
                    file_input = self._get_intercepted_input()
                    
                    if not file_input:
                        print("⚠️ 가로채기 실패, DOM에서 직접 검색...")
                        inputs = self.driver.find_elements(By.CSS_SELECTOR, 'input[type="file"]')
                        if inputs:
                            file_input = inputs[-1]
                            
                    if file_input:
                        import os
                        abs_paths = [os.path.abspath(p) for p in image_paths]
                        self._send_file_to_input(file_input, "\n".join(abs_paths))
                        print(f"✅ 이미지 파일 전송 성공 (Finder 없이)")
                        time.sleep(3)
                        
                        # 📸 사진 첨부 방식 팝업 처리
                        try:
                            # 팝업이 나타날 때까지 대기
                            WebDriverWait(self.driver, 10).until(
                                EC.presence_of_element_located((By.XPATH, "//*[contains(text(), '사진 첨부 방식')]"))
                            )
                            print("✨ 사진 첨부 방식 팝업 감지됨. '개별사진' 선택 중...")
                            
                            # 여러 벌의 셀렉터로 '개별사진' 클릭 시도
                            click_success = False
                            selectors = [
                                "//button[contains(., '개별사진')]",
                                "//li[contains(., '개별사진')]",
                                "//span[contains(text(), '개별사진')]/ancestor::button",
                                "//div[contains(@class, 'individual')]//button"
                            ]
                            
                            for sel in selectors:
                                try:
                                    target = self.driver.find_element(By.XPATH, sel)
                                    if target.is_displayed():
                                        self.driver.execute_script("arguments[0].click();", target)
                                        click_success = True
                                        print(f"✅ '개별사진' 선택 완료 (Selector: {sel})")
                                        break
                                except: continue
                                
                            if not click_success:
                                # 텍스트 기반으로 모든 요소를 뒤져서 클릭
                                self.driver.execute_script("""
                                    const elements = document.querySelectorAll('button, li, span, div, strong');
                                    for (const el of elements) {
                                        if (el.innerText.includes('개별사진')) {
                                            el.click();
                                            return true;
                                        }
                                    }
                                    return false;
                                """)
                                
                            time.sleep(0.5)
                            
                            # 📸 '확인' 버튼 클릭하여 팝업 닫기 (매우 중요: 안 닫으면 등록 버튼 안 눌림)
                            self.driver.execute_script("""
                                const confirmBtns = Array.from(document.querySelectorAll('button'));
                                const confirmTarget = confirmBtns.find(b => 
                                    b.offsetParent !== null && 
                                    (b.innerText.includes('확인') || b.innerText.includes('적용'))
                                );
                                if(confirmTarget) {
                                    confirmTarget.click();
                                }
                            """)
                            print("✅ '개별사진' 확인 버튼 클릭 완료")
                            
                        except Exception as pop_err:
                            print(f"ℹ️ 사진 첨부 방식 팝업이 표시되지 않았거나 자동으로 넘어갔습니다.")

                        time.sleep(min(15, len(image_paths) * 2))  # 업로드 대기
                        print("✅ 이미지 업로드 프로세스 완료")
                    else:
                        print("⚠️ 이미지 업로드 요소를 찾을 수 없습니다.")
                        
                    # 이미지 업로드 후 React 상태 업데이트를 위해 에디터에 강제 이벤트 발생
                    try:
                        print("ℹ️ 이미지 업로드 후 에디터 상태 갱신 중...")
                        self.driver.execute_script("""
                            const editor = document.querySelector('.se-main-container, .se-content, [contenteditable="true"]');
                            if(editor) {
                                editor.focus();
                                const inputEvent = new Event('input', { bubbles: true });
                                editor.dispatchEvent(inputEvent);
                                const keyupEvent = new KeyboardEvent('keyup', { bubbles: true, key: ' ' });
                                editor.dispatchEvent(keyupEvent);
                            }
                        """)
                        time.sleep(1)
                    except Exception as e:
                        print(f"⚠️ 에디터 상태 갱신 실패 (무시됨): {e}")
                        
                except Exception as img_err:
                    print(f"⚠️ 이미지 업로드 실패: {img_err}")
            
            # 4. 등록 버튼 클릭 및 검증 루프 (최대 5회 시도)
            print("🚀 등록 버튼 클릭 시도...")
            write_window_handle = None
            try:
                write_window_handle = self.driver.current_window_handle
            except Exception:
                pass

            success_post = False
            for attempt in range(5):
                submit_btn = None
                try:
                    # 1순위: 에디터 상단/도구 영역의 정확한 '등록' 버튼 (하위 span 텍스트 포함)
                    xpath_candidates = [
                        "//div[contains(@class, 'WritingHeader') or contains(@class, 'ArticleWritingHeader') or contains(@class, 'tool_area')]//a[contains(@class, 'BaseButton--skinGreen') and normalize-space(.)='등록']",
                        "//div[contains(@class, 'WritingHeader') or contains(@class, 'ArticleWritingHeader') or contains(@class, 'tool_area')]//button[contains(@class, 'BaseButton--skinGreen') and normalize-space(.)='등록']",
                        "//a[contains(@class, 'BaseButton--skinGreen') and normalize-space(.)='등록']",
                        "//button[contains(@class, 'BaseButton--skinGreen') and normalize-space(.)='등록']",
                        "//button[normalize-space(.)='등록']",
                        "//a[normalize-space(.)='등록']",
                    ]
                    for xpath in xpath_candidates:
                        try:
                            btns = self.driver.find_elements(By.XPATH, xpath)
                            for btn in btns:
                                if self._is_valid_submit_candidate(btn):
                                    submit_btn = btn
                                    break
                        except Exception:
                            pass
                        if submit_btn:
                            break
                except Exception:
                    pass
                
                if submit_btn:
                    try:
                        tag_name = getattr(submit_btn, "tag_name", "")
                        cls_name = submit_btn.get_attribute("class") or ""
                        print(f"[Step 4] [NaverCafe] 등록 버튼 매칭: <{tag_name} class='{cls_name[:60]}'> (시도 {attempt+1}/5)")
                        self.driver.execute_script("""
                            arguments[0].removeAttribute('disabled');
                            arguments[0].removeAttribute('aria-disabled');
                            arguments[0].classList.remove('disabled');
                            arguments[0].scrollIntoView({block: 'center'});
                        """, submit_btn)
                        time.sleep(0.5)
                        
                        # 강력한 JS 이벤트 트리거 (React 감지 우회)
                        self.driver.execute_script("""
                            var el = arguments[0];
                            var ev1 = new MouseEvent('mousedown', {bubbles: true, cancelable: true, view: window});
                            var ev2 = new MouseEvent('mouseup', {bubbles: true, cancelable: true, view: window});
                            var ev3 = new MouseEvent('click', {bubbles: true, cancelable: true, view: window});
                            el.dispatchEvent(ev1);
                            el.dispatchEvent(ev2);
                            el.dispatchEvent(ev3);
                        """, submit_btn)
                        
                        # Fallback click
                        submit_btn.click()
                        print(f"🚀 등록 버튼 클릭 완료 (시도 {attempt+1}/5)")
                    except Exception:
                        pass
                else:
                    print(f"⚠️ 정확한 등록 버튼을 XPath로 찾지 못해 엄격한 JS 탐색 실행 (시도 {attempt+1}/5)")
                    try:
                        clicked_info = self.driver.execute_script("""
                            const isStrictSubmit = (el) => {
                                if (!el || el.offsetParent === null) return false;
                                const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                                if (txt !== '등록') return false;
                                if ((el.getAttribute('target') || '').toLowerCase() === '_blank') return false;
                                const href = (el.getAttribute('href') || '').trim().toLowerCase();
                                if (href && href !== '#' && !href.startsWith('javascript')) return false;
                                return true;
                            };
                            const all = Array.from(document.querySelectorAll('a, button')).filter(isStrictSubmit);
                            const headerMatch = all.find(el => el.closest('.WritingHeader, .ArticleWritingHeader, .tool_area, header'));
                            const greenMatch = all.find(el => el.classList.contains('BaseButton--skinGreen'));
                            const target = headerMatch || greenMatch || all[0];
                            if (!target) return null;
                            target.removeAttribute('disabled');
                            target.removeAttribute('aria-disabled');
                            target.classList.remove('disabled');
                            target.scrollIntoView({block: 'center'});
                            target.click();
                            return target.tagName + ':' + (target.className || '');
                        """)
                        print(f"ℹ️ 엄격 JS 클릭 결과: {clicked_info}")
                    except Exception:
                        pass
                
                time.sleep(4)
                
                # 등록 후 팝업(경고창)이 뜨는지 확인
                try:
                    alert = self.driver.switch_to.alert
                    print(f"⚠️ 등록 중 알림 발생: {alert.text}")
                    alert.accept()
                    time.sleep(2)
                except Exception:
                    pass

                if write_window_handle:
                    self._close_stray_tabs(write_window_handle)
                
                # 완료 후 게시글 페이지로 이동했는지 확인
                if "write" not in self.driver.current_url:
                    print("✅ 카페 포스팅 성공 및 페이지 전환 확인!")
                    success_post = True
                    break
                else:
                    print(f"⏳ 페이지 전환 대기 중... (현재 URL: {self.driver.current_url})")
            
            if success_post:
                return True
            else:
                print("⚠️ 5회 클릭 시도에도 작문 페이지를 벗어나지 못했습니다. (수동 등록 필요)")
                return False
                
        except Exception as e:
            print(f"❌ 카페 포스팅 중 오류 발생: {e}")
            traceback.print_exc()
            return False

    def _get_club_id(self, cafe_url):
        """카페 URL에서 clubid를 추출하거나 메타 태그에서 찾음"""
        try:
            print(f"🔍 카페 정보를 가져오는 중: {cafe_url}")
            self.driver.get(cafe_url)
            time.sleep(2)
            
            # 페이지 소스에서 g_sClubId 변수 검색
            page_source = self.driver.page_source
            import re
            
            # 패턴 1: g_sClubId = "12345678"
            match = re.search(r"g_sClubId\s*=\s*['\"](\d+)['\"]", page_source)
            if match:
                club_id = match.group(1)
                print(f"🎯 Club ID 발견 (Pattern 1): {club_id}")
                return club_id
                
            # 패턴 2: URL에 포함된 경우
            match = re.search(r"clubid=(\d+)", self.driver.current_url)
            if match:
                print(f"🎯 Club ID 발견 (Pattern 2): {match.group(1)}")
                return match.group(1)
                
            print("⚠️ Club ID를 자동으로 찾지 못했습니다.")
            return None
        except Exception as e:
            print(f"❌ Club ID 추출 실패: {e}")
            return None
