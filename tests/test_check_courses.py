import contextlib
import io
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

import requests
from playwright.sync_api import sync_playwright

import check_courses


class SupportDialogTests(unittest.TestCase):
    def test_support_dialog_is_dismissed_before_login(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_content("""
                <input type="password" oninput="document.querySelector('[role=dialog]').hidden = false">
                <button onclick="this.textContent = 'Clicked'">Đăng nhập</button>
                <div role="dialog" hidden style="position: fixed; inset: 0; background: white">
                    Hỗ trợ khách hàng
                    <button onclick="this.parentElement.hidden = true">Tôi đã hiểu</button>
                </div>
            """)
            check_courses.handle_support_dialog(page)
            page.locator("input").fill("password")
            page.get_by_role("button", name="Đăng nhập").click(timeout=3000)
            self.assertEqual(page.get_by_role("button", name="Clicked").count(), 1)
            self.assertTrue(page.get_by_role("dialog").is_hidden())

    def test_login_without_dialog(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_content('<button onclick="this.textContent = \'Clicked\'">Đăng nhập</button>')
            check_courses.handle_support_dialog(page)
            page.get_by_role("button", name="Đăng nhập").click(timeout=3000)
            self.assertEqual(page.get_by_role("button", name="Clicked").count(), 1)


class TelegramTests(unittest.TestCase):
    @patch.object(check_courses, "TELEGRAM_TOKEN", "test-token")
    @patch.object(check_courses, "TELEGRAM_CHAT_ID", "test-chat")
    @patch("check_courses.requests.post")
    def test_api_error_reports_description_without_token(self, post):
        post.return_value.ok = False
        post.return_value.status_code = 400
        post.return_value.json.return_value = {
            "ok": False,
            "description": "Bad Request: can't parse entities test-token",
        }
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertFalse(check_courses.send_telegram("message"))
        self.assertIn("can't parse entities", output.getvalue())
        self.assertNotIn("test-token", output.getvalue())

    @patch.object(check_courses, "TELEGRAM_TOKEN", "test-token")
    @patch.object(check_courses, "TELEGRAM_CHAT_ID", "test-chat")
    @patch("check_courses.requests.post", side_effect=requests.ConnectionError("test-token"))
    def test_connection_error_does_not_expose_token(self, post):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertFalse(check_courses.send_telegram("message"))
        self.assertIn("ConnectionError", output.getvalue())
        self.assertNotIn("test-token", output.getvalue())

    @patch.object(check_courses, "TELEGRAM_TOKEN", "test-token")
    @patch.object(check_courses, "TELEGRAM_CHAT_ID", "test-chat")
    @patch("check_courses.requests.post")
    def test_success(self, post):
        post.return_value.ok = True
        post.return_value.json.return_value = {"ok": True}
        self.assertTrue(check_courses.send_telegram("message"))

    @patch.object(check_courses, "USERNAME", "user")
    @patch.object(check_courses, "PASSWORD", "password")
    @patch("check_courses.send_telegram")
    @patch("check_courses.get_worksheet", side_effect=ValueError("<button> & error"))
    def test_error_message_escapes_html(self, worksheet, send):
        with self.assertRaises(SystemExit):
            check_courses.main()
        self.assertIn("&lt;button&gt; &amp; error", send.call_args.args[0])

    @patch.object(check_courses, "USERNAME", "user")
    @patch.object(check_courses, "PASSWORD", "password")
    @patch.object(check_courses, "LINK_CHECK", "https://example.com/?a=1&b='2'")
    @patch("check_courses.save_courses_to_sheet")
    @patch("check_courses.extract_courses", return_value=[
        {"title": "Course <one> & more", "text": "30 Tháng 1, 2027 30%"}
    ])
    @patch("check_courses.send_telegram", return_value=False)
    @patch("check_courses.load_course_rows", return_value={})
    @patch("check_courses.prepare_worksheet")
    @patch("check_courses.get_worksheet")
    @patch("check_courses.sync_playwright")
    def test_failed_notification_does_not_save_courses(
        self, playwright, worksheet, prepare, saved, send, extract, save
    ):
        page = playwright.return_value.__enter__.return_value.chromium.launch.return_value.new_context.return_value.new_page.return_value
        page.url = "https://example.com/dashboard"
        page.locator.return_value.count.return_value = 0
        with self.assertRaises(SystemExit):
            check_courses.main()
        message = send.call_args.args[0]
        self.assertIn("Course &lt;one&gt; &amp; more", message)
        self.assertIn("Hoàn thành: 30%", message)
        self.assertIn("a=1&amp;b=&#39;2&#39;", message)
        save.assert_not_called()


class CourseDataTests(unittest.TestCase):
    def test_extract_course_card_details(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_content("""
                <article class="course-card">
                    <span>30 Tháng 1, 2027</span>
                    <h3 class="course-title">GVPT 03: Phát triển chuyên môn của bản thân</h3>
                    <div class="progress">30%</div>
                </article>
            """)
            try:
                courses = check_courses.extract_courses(page)
            finally:
                browser.close()

        self.assertEqual(len(courses), 1)
        self.assertEqual(courses[0]["title"], "GVPT 03: Phát triển chuyên môn của bản thân")
        self.assertEqual(check_courses.parse_deadline(courses[0]["text"]), "2027-01-30")
        self.assertEqual(check_courses.parse_progress(courses[0]["text"]), 30)

    def test_parse_deadline_and_progress_from_course_card(self):
        card_text = "30 Tháng 1, 2027 GVPT 03 Phát triển chuyên môn 30%"
        self.assertEqual(check_courses.parse_deadline(card_text), "2027-01-30")
        self.assertEqual(check_courses.parse_progress(card_text), 30)

    def test_status_uses_three_and_seven_day_thresholds(self):
        today = datetime(2027, 1, 27).date()
        self.assertEqual(check_courses.get_status("2027-01-30", today), "RẤT GẤP")
        self.assertEqual(check_courses.get_status("2027-02-03", today), "GẤP")
        self.assertEqual(check_courses.get_status("2027-02-04", today), "BÌNH THƯỜNG")
        self.assertEqual(check_courses.get_status("2027-01-26", today), "RẤT GẤP")

    def test_incomplete_course_reminds_after_24_hours(self):
        now = datetime(2027, 1, 1, 12, 0)
        course = {"progress": 30}
        saved = {"values": ["Course", "01/01/2027", "", "30%", "2027-01-01 11:00:00"]}
        self.assertFalse(check_courses.should_notify(course, saved, now))
        self.assertTrue(check_courses.should_notify(course, saved, datetime(2027, 1, 2, 12, 0)))

    def test_completed_course_does_not_remind(self):
        course = {"progress": 100}
        saved = {"values": ["Course", "01/01/2027", "", "100%", ""]}
        self.assertFalse(check_courses.should_notify(course, saved, datetime(2027, 1, 2)))

    def test_new_course_row_contains_added_columns_and_status_last(self):
        worksheet = Mock()
        course = {
            "title": "Course",
            "deadline": "2027-01-30",
            "progress": 30,
        }
        now = datetime(2027, 1, 27, 12, 0)

        check_courses.save_courses_to_sheet(worksheet, [course], {}, {"Course"}, now)

        row = worksheet.append_rows.call_args.args[0][0]
        self.assertEqual(row[2:4], ["2027-01-30", "30%"])
        self.assertEqual(row[4], "2027-01-27 12:00:00")
        self.assertEqual(row[5], "RẤT GẤP")


if __name__ == "__main__":
    unittest.main()
