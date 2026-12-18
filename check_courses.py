import os
import sys
import json
from html import escape
import requests
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime
from playwright.sync_api import sync_playwright

# Lấy thông tin bảo mật từ GitHub Secrets
USERNAME = os.environ.get("TAPHUAN_USER")
PASSWORD = os.environ.get("TAPHUAN_PASS")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GOOGLE_CREDENTIALS = os.environ.get("GOOGLE_CREDENTIALS")
GOOGLE_SHEET_ID = os.environ.get("GOOGLE_SHEET_ID")

# Lấy 2 link từ Secrets (có giá trị dự phòng nếu thiếu)
LINK_LOGIN = os.environ.get("LINK_LOGIN", "https://taphuan.csdl.edu.vn/user/login")
LINK_CHECK = os.environ.get("LINK_CHECK", "https://taphuan.csdl.edu.vn/dashboard/in-progress-courses")


def send_telegram(message: str) -> bool:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Thiếu TELEGRAM_TOKEN hoặc TELEGRAM_CHAT_ID.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
    except requests.RequestException as e:
        print(f"Lỗi kết nối Telegram: {type(e).__name__}")
        return False

    try:
        result = r.json()
    except ValueError:
        print(f"Telegram trả về phản hồi không hợp lệ (HTTP {r.status_code}).")
        return False
    if not r.ok or not isinstance(result, dict) or result.get("ok") is not True:
        description = result.get("description", "Không có mô tả") if isinstance(result, dict) else "Không có mô tả"
        print(f"Lỗi gửi Telegram (HTTP {r.status_code}): {str(description).replace(TELEGRAM_TOKEN, '[đã ẩn]')}")
        return False
    print("Đã gửi Telegram thành công.")
    return True


def handle_support_dialog(page):
    dialog = page.get_by_role("dialog").filter(has_text="Hỗ trợ khách hàng")
    page.add_locator_handler(
        dialog,
        lambda modal: modal.get_by_role("button", name="Tôi đã hiểu", exact=True).click(),
    )


def get_worksheet():
    """Kết nối tới Google Sheets bằng Service Account từ GitHub Secrets."""
    if not GOOGLE_CREDENTIALS or not GOOGLE_SHEET_ID:
        raise ValueError("Thiếu GOOGLE_CREDENTIALS hoặc GOOGLE_SHEET_ID trong Secrets.")

    creds_dict = json.loads(GOOGLE_CREDENTIALS)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    client = gspread.authorize(creds)
    return client.open_by_key(GOOGLE_SHEET_ID).sheet1


def load_seen_courses(worksheet) -> set:
    """Đọc toàn bộ tên bài học đã lưu ở cột A (bỏ qua dòng tiêu đề hàng 1)."""
    col_values = worksheet.col_values(1)
    if len(col_values) <= 1:
        return set()
    return {name.strip() for name in col_values[1:] if name.strip()}


def save_new_courses_to_sheet(worksheet, new_courses: list):
    """Ghi nối tiếp các bài học mới vào cuối bảng tính."""
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
    rows_to_add = [[course, now_str] for course in new_courses]
    worksheet.append_rows(rows_to_add, value_input_option="USER_ENTERED")
    print(f"Đã ghi {len(rows_to_add)} dòng mới vào Google Sheets.")


def main():
    if not USERNAME or not PASSWORD:
        print("Lỗi: Chưa cấu hình TAPHUAN_USER hoặc TAPHUAN_PASS trong Secrets.")
        sys.exit(1)

    try:
        worksheet = get_worksheet()
        seen_courses = load_seen_courses(worksheet)
        print(f"Đã tải {len(seen_courses)} bài học đã lưu từ Google Sheets.")
    except Exception as e:
        print(f"Lỗi kết nối Google Sheets: {e}")
        send_telegram(f"⚠️ <b>Lỗi kết nối Google Sheets:</b>\n<code>{escape(str(e)[:200], quote=False)}</code>")
        sys.exit(1)

    found_courses = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = context.new_page()
        page.set_default_timeout(30000)

        try:
            # Bước 1: Mở thẳng trang đăng nhập
            print(f"Đang mở trang đăng nhập: {LINK_LOGIN}")
            page.goto(LINK_LOGIN, wait_until="networkidle")
            handle_support_dialog(page)

            user_input = page.locator("input[type='text'], input[name*='user'], input[name*='email']").first
            pass_input = page.locator("input[type='password']").first

            user_input.fill(USERNAME)
            pass_input.fill(PASSWORD)

            submit_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Đăng nhập')").first
            submit_btn.click()

            # Chờ đăng nhập hoàn tất
            page.wait_for_timeout(5000)
            page.wait_for_load_state("networkidle")

            # Kiểm tra xem có bị kẹt ở màn hình đăng nhập không
            if "user/login" in page.url or page.locator("input[type='password']").count() > 0:
                page.screenshot(path="debug.png", full_page=True)
                send_telegram("⚠️ <b>Cảnh báo:</b> Không đăng nhập được vào taphuan.csdl.edu.vn (kiểm tra debug.png trên GitHub Actions).")
                sys.exit(1)

            # Bước 2: Chuyển thẳng sang trang kiểm tra khóa học đang diễn ra
            print(f"Đăng nhập thành công! Đang chuyển tới: {LINK_CHECK}")
            page.goto(LINK_CHECK, wait_until="networkidle")
            page.wait_for_timeout(4000)  # Chờ danh sách khóa học load bằng JavaScript

            # Quét tiêu đề các khóa học trong trang in-progress-courses
            items = page.locator(".course-title, .card-title, h3, h4, .module-name, .course-name").all_inner_texts()
            for text in items:
                clean_text = " ".join(text.split()).strip()
                if len(clean_text) >= 10 and clean_text not in found_courses:
                    found_courses.append(clean_text)

            print(f"Tìm thấy {len(found_courses)} mục trên trang {LINK_CHECK}.")
            page.screenshot(path="debug.png", full_page=True)

        except Exception as e:
            print(f"Lỗi khi chạy Playwright: {e}")
            page.screenshot(path="debug.png", full_page=True)
            send_telegram(f"⚠️ <b>Lỗi quét taphuan.csdl.edu.vn:</b>\n<code>{escape(str(e)[:200], quote=False)}</code>")
            sys.exit(1)
        finally:
            browser.close()

    # Bước 3: Lọc ra những khóa học CHƯA có trong Google Sheets
    new_courses = [c for c in found_courses if c not in seen_courses]

    if new_courses:
        now = datetime.now().strftime("%d/%m/%Y %H:%M")
        msg_lines = [f"🔔 <b>Phát hiện {len(new_courses)} khóa học mới trên Tập huấn CSDL ({now}):</b>\n"]
        for i, c in enumerate(new_courses, 1):
            msg_lines.append(f"{i}. {escape(c, quote=False)}")
        safe_link = escape(LINK_CHECK, quote=True).replace("&#x27;", "&#39;")
        msg_lines.append(f"\n👉 <a href='{safe_link}'>Mở danh sách khóa học</a>")

        if not send_telegram("\n".join(msg_lines)):
            print("Không ghi khóa học vào Google Sheets vì gửi Telegram thất bại.")
            sys.exit(1)

        # Ghi vết trực tiếp vào Google Sheets
        save_new_courses_to_sheet(worksheet, new_courses)
    else:
        print("Không có khóa học mới.")


if __name__ == "__main__":
    main()