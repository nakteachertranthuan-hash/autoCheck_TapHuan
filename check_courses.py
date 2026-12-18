import os
import sys
import json
import re
from datetime import datetime, timedelta
from html import escape

import requests
import gspread
from google.oauth2.service_account import Credentials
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
SHEET_HEADERS = ["KhoaHoc", "NgayPhatHien", "NgayKetThuc", "TiLeHoc", "LanThongBaoCuoi", "STATUS"]
NOTIFICATION_INTERVAL = timedelta(hours=24)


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


def prepare_worksheet(worksheet):
    headers = worksheet.row_values(1)
    if headers[:len(SHEET_HEADERS)] != SHEET_HEADERS:
        worksheet.update("A1:F1", [SHEET_HEADERS], value_input_option="USER_ENTERED")


def load_course_rows(worksheet) -> dict:
    """Load saved course data, keyed by course name."""
    rows = worksheet.get_all_values()
    return {
        row[0].strip(): {"row_number": index, "values": row}
        for index, row in enumerate(rows[1:], start=2)
        if row and row[0].strip()
    }


def parse_deadline(text: str) -> str:
    match = re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2}),?\s+(\d{4})", text, re.IGNORECASE)
    if match:
        day, month, year = map(int, match.groups())
        try:
            return datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return ""

    match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text)
    if match:
        day, month, year = map(int, match.groups())
        try:
            return datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return ""
    return ""


def parse_progress(text: str):
    match = re.search(r"\b(\d{1,3})\s*%", text)
    if not match:
        return None
    return min(int(match.group(1)), 100)


def extract_courses(page) -> list:
    """Extract course title, deadline and completion from each course card."""
    return page.evaluate("""() => {
        const titleSelector = ".course-title, .card-title, h3, h4, .module-name, .course-name";
        const titleNodes = [...document.querySelectorAll(titleSelector)];
        const seen = new Set();
        return titleNodes.flatMap(node => {
            const title = (node.innerText || "").replace(/\\s+/g, " ").trim();
            if (title.length < 10 || seen.has(title)) return [];
            seen.add(title);

            let card = node;
            let text = title;
            for (let depth = 0; card && depth < 7; depth++, card = card.parentElement) {
                const candidate = card.innerText || "";
                if (/\\d{1,2}\\s+tháng\\s+\\d{1,2},?\\s+\\d{4}/i.test(candidate) &&
                    /\\d{1,3}\\s*%/.test(candidate)) {
                    text = candidate;
                    break;
                }
            }
            return [{ title, text }];
        });
    }""")


def get_status(deadline: str, today=None) -> str:
    if not deadline:
        return ""
    try:
        end_date = datetime.strptime(deadline, "%Y-%m-%d").date()
    except ValueError:
        return ""
    days_remaining = (end_date - (today or datetime.now().date())).days
    if days_remaining <= 3:
        return "RẤT GẤP"
    if days_remaining <= 7:
        return "GẤP"
    return "BÌNH THƯỜNG"


def should_notify(course: dict, saved: dict, now: datetime) -> bool:
    if saved is None:
        return True
    progress = course["progress"]
    if progress is None or progress >= 100:
        return False
    values = saved["values"]
    last_notified = values[4] if len(values) > 4 else ""
    if not last_notified:
        return True
    try:
        notified_at = datetime.strptime(last_notified, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return now - notified_at >= NOTIFICATION_INTERVAL


def save_courses_to_sheet(worksheet, courses: list, saved_courses: dict, notified_names: set, now: datetime):
    """Update course details while preserving first-discovered timestamps."""
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    new_rows = []
    for course in courses:
        name = course["title"]
        deadline = course["deadline"]
        progress = "" if course["progress"] is None else f'{course["progress"]}%'
        last_notified = now_str if name in notified_names else ""
        status = get_status(deadline, now.date())
        saved = saved_courses.get(name)
        if saved is None:
            new_rows.append([name, now.strftime("%d/%m/%Y %H:%M"), deadline, progress, last_notified, status])
            continue

        values = saved["values"]
        previous_notification = values[4] if len(values) > 4 else ""
        if name not in notified_names:
            last_notified = previous_notification
        worksheet.update(
            f"C{saved['row_number']}:F{saved['row_number']}",
            [[deadline, progress, last_notified, status]],
            value_input_option="USER_ENTERED",
        )

    if new_rows:
        worksheet.append_rows(new_rows, value_input_option="USER_ENTERED")
    print(f"Đã cập nhật {len(courses)} khóa học vào Google Sheets.")


def build_notification(courses: list, now: datetime) -> str:
    msg_lines = [f"🔔 <b>Có {len(courses)} khóa học cần theo dõi ({now.strftime('%d/%m/%Y %H:%M')}):</b>\n"]
    for index, course in enumerate(courses, 1):
        details = []
        if course["deadline"]:
            deadline = datetime.strptime(course["deadline"], "%Y-%m-%d").strftime("%d/%m/%Y")
            details.append(f"Hạn: {deadline}")
        if course["progress"] is not None:
            details.append(f"Hoàn thành: {course['progress']}%")
        if course["status"]:
            details.append(f"STATUS: {course['status']}")
        suffix = f" ({' | '.join(details)})" if details else ""
        msg_lines.append(f"{index}. {escape(course['title'], quote=False)}{suffix}")
    safe_link = escape(LINK_CHECK, quote=True).replace("&#x27;", "&#39;")
    msg_lines.append(f"\n👉 <a href='{safe_link}'>Mở danh sách khóa học</a>")
    return "\n".join(msg_lines)


def main():
    if not USERNAME or not PASSWORD:
        print("Lỗi: Chưa cấu hình TAPHUAN_USER hoặc TAPHUAN_PASS trong Secrets.")
        sys.exit(1)

    try:
        worksheet = get_worksheet()
        prepare_worksheet(worksheet)
        saved_courses = load_course_rows(worksheet)
        print(f"Đã tải {len(saved_courses)} khóa học đã lưu từ Google Sheets.")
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
            items = extract_courses(page)
            found_titles = set()
            for item in items:
                title = " ".join(item["title"].split()).strip()
                if title and title not in found_titles:
                    found_titles.add(title)
                    found_courses.append({
                        "title": title,
                        "deadline": parse_deadline(item["text"]),
                        "progress": parse_progress(item["text"]),
                    })

            print(f"Tìm thấy {len(found_courses)} khóa học trên trang {LINK_CHECK}.")
            page.screenshot(path="debug.png", full_page=True)

        except Exception as e:
            print(f"Lỗi khi chạy Playwright: {e}")
            page.screenshot(path="debug.png", full_page=True)
            send_telegram(f"⚠️ <b>Lỗi quét taphuan.csdl.edu.vn:</b>\n<code>{escape(str(e)[:200], quote=False)}</code>")
            sys.exit(1)
        finally:
            browser.close()

    now = datetime.now()
    for course in found_courses:
        saved = saved_courses.get(course["title"])
        if saved:
            values = saved["values"]
            if not course["deadline"] and len(values) > 2:
                course["deadline"] = parse_deadline(values[2])
            if course["progress"] is None and len(values) > 3:
                course["progress"] = parse_progress(values[3])
        course["status"] = get_status(course["deadline"], now.date())
    notifications = [
        course for course in found_courses
        if should_notify(course, saved_courses.get(course["title"]), now)
    ]
    if notifications and not send_telegram(build_notification(notifications, now)):
        print("Không cập nhật Google Sheets vì gửi Telegram thất bại.")
        sys.exit(1)

    save_courses_to_sheet(
        worksheet,
        found_courses,
        saved_courses,
        {course["title"] for course in notifications},
        now,
    )


if __name__ == "__main__":
    main()