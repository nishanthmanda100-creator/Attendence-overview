import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

from app import create_app
from db import get_connection, get_db_path


class AttendanceAppTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_attendance.db")
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": self.db_path,
                "SEED_SAMPLES": False,
                "SECRET_KEY": "test-secret-key",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def login(self, username="admin", password="admin123"):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=True,
        )

    def add_student_via_post(
        self,
        roll_number="CSE2401",
        name="Aarav Sharma",
        email="aarav@college.edu",
        department="CSE",
        year="2",
        section="A",
    ):
        return self.client.post(
            "/students/add",
            data={
                "roll_number": roll_number,
                "name": name,
                "email": email,
                "department": department,
                "year": year,
                "section": section,
            },
            follow_redirects=True,
        )

    def test_protected_routes_require_login(self):
        protected = [
            "/",
            "/dashboard",
            "/students",
            "/students/add",
            "/attendance",
            "/reports",
            "/reports/export",
        ]
        for path in protected:
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 302, f"Expected redirect for {path}")
            self.assertIn("/login", resp.headers["Location"])

    def test_login_hashed_password_and_logout(self):
        conn = get_connection(self.db_path)
        user = conn.execute("SELECT password_hash FROM users WHERE username = 'admin'").fetchone()
        conn.close()
        self.assertIsNotNone(user)
        self.assertNotEqual(user["password_hash"], "admin123")

        bad_resp = self.client.post(
            "/login",
            data={"username": "admin", "password": "wrong-password"},
        )
        self.assertEqual(bad_resp.status_code, 401)
        self.assertIn(b"Invalid username or password", bad_resp.data)

        good_resp = self.login()
        self.assertEqual(good_resp.status_code, 200)
        self.assertIn(b"Attendance Overview", good_resp.data)

        logout_resp = self.client.post("/logout", follow_redirects=True)
        self.assertEqual(logout_resp.status_code, 200)
        self.assertIn(b"signed out", logout_resp.data)

        after_logout = self.client.get("/dashboard")
        self.assertEqual(after_logout.status_code, 302)

    def test_student_crud_search_and_uniqueness(self):
        self.login()

        # Register valid student
        resp = self.add_student_via_post("CSE2401", "Aarav Sharma", "aarav@college.edu", "CSE", "2", "A")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"CSE2401", resp.data)
        self.assertIn(b"Aarav Sharma", resp.data)

        # Duplicate roll number rejected
        dup = self.client.post(
            "/students/add",
            data={
                "roll_number": "cse2401",
                "name": "Other Student",
                "email": "",
                "department": "CSE",
                "year": "2",
                "section": "A",
            },
        )
        self.assertEqual(dup.status_code, 400)
        self.assertIn(b"already exists", dup.data)

        # Invalid email rejected
        bad_email = self.client.post(
            "/students/add",
            data={
                "roll_number": "CSE2402",
                "name": "Diya Nair",
                "email": "not-an-email",
                "department": "CSE",
                "year": "2",
                "section": "A",
            },
        )
        self.assertEqual(bad_email.status_code, 400)
        self.assertIn(b"Email format looks invalid", bad_email.data)

        # Add second student without email (optional)
        self.add_student_via_post("ECE2401", "Rohan Verma", "", "ECE", "2", "B")

        # Search by name
        search_resp = self.client.get("/students?q=Rohan")
        self.assertIn(b"Showing 1 student", search_resp.data)
        self.assertIn(b"ECE2401", search_resp.data)
        self.assertNotIn(b"Aarav Sharma", search_resp.data)

        # Edit student
        conn = get_connection(self.db_path)
        sid = conn.execute("SELECT id FROM students WHERE roll_number = 'CSE2401'").fetchone()["id"]
        conn.close()

        edit_resp = self.client.post(
            f"/students/{sid}/edit",
            data={
                "roll_number": "CSE2401",
                "name": "Aarav S. Updated",
                "email": "aarav.new@college.edu",
                "department": "CSE",
                "year": "2",
                "section": "A",
            },
            follow_redirects=True,
        )
        self.assertEqual(edit_resp.status_code, 200)
        self.assertIn(b"Aarav S. Updated", edit_resp.data)

        # Delete student
        del_resp = self.client.post(f"/students/{sid}/delete", follow_redirects=True)
        self.assertEqual(del_resp.status_code, 200)
        self.assertIn(b"Deleted Aarav S. Updated", del_resp.data)

    def test_attendance_duplicate_prevention_and_validation(self):
        self.login()
        self.add_student_via_post("CSE2401", "Aarav Sharma", "", "CSE", "2", "A")
        self.add_student_via_post("CSE2402", "Diya Nair", "", "CSE", "2", "A")

        conn = get_connection(self.db_path)
        ids = [
            r["id"]
            for r in conn.execute("SELECT id FROM students ORDER BY roll_number").fetchall()
        ]
        conn.close()

        # Invalid status rejected
        bad_status = self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": "2026-12-01",
                "student_ids": [str(ids[0]), str(ids[1])],
                f"status_{ids[0]}": "Present",
                f"status_{ids[1]}": "Late",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Invalid attendance status", bad_status.data)

        # Invalid date rejected
        bad_date = self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": "2026-13-45",
                "student_ids": [str(ids[0])],
                f"status_{ids[0]}": "Present",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Invalid attendance date", bad_date.data)

        # Initial save
        first_save = self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": "2026-12-01",
                "student_ids": [str(ids[0]), str(ids[1])],
                f"status_{ids[0]}": "Present",
                f"status_{ids[1]}": "Absent",
            },
            follow_redirects=True,
        )
        self.assertIn(b"2 new, 0 updated", first_save.data)

        # Re-save same date updates instead of duplicating
        second_save = self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": "2026-12-01",
                "student_ids": [str(ids[0]), str(ids[1])],
                f"status_{ids[0]}": "Present",
                f"status_{ids[1]}": "Present",
            },
            follow_redirects=True,
        )
        self.assertIn(b"0 new, 2 updated", second_save.data)

        conn = get_connection(self.db_path)
        count = conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
        statuses = {
            r["student_id"]: r["status"]
            for r in conn.execute("SELECT student_id, status FROM attendance").fetchall()
        }
        conn.close()

        self.assertEqual(count, 2)
        self.assertEqual(statuses[ids[0]], "Present")
        self.assertEqual(statuses[ids[1]], "Present")

    def test_reports_percentages_dashboard_and_csv_export(self):
        self.login()
        self.add_student_via_post("CSE2401", "=FormulaName", "", "CSE", "2", "A")
        self.add_student_via_post("CSE2402", "Diya Nair", "", "CSE", "2", "A")

        conn = get_connection(self.db_path)
        ids = [
            r["id"]
            for r in conn.execute("SELECT id FROM students ORDER BY roll_number").fetchall()
        ]
        conn.close()

        today_str = date.today().isoformat()
        # Day 1 (today): CSE2401 Present, CSE2402 Absent
        self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": today_str,
                "student_ids": [str(ids[0]), str(ids[1])],
                f"status_{ids[0]}": "Present",
                f"status_{ids[1]}": "Absent",
            },
        )
        # Day 2 (Nov 2026): CSE2401 Present, CSE2402 Absent -> CSE2401=100%, CSE2402=0%
        self.client.post(
            "/attendance",
            data={
                "department": "CSE",
                "year": "2",
                "section": "A",
                "date": "2026-11-15",
                "student_ids": [str(ids[0]), str(ids[1])],
                f"status_{ids[0]}": "Present",
                f"status_{ids[1]}": "Absent",
            },
        )

        # Dashboard checks
        dash = self.client.get("/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b"50.0%", dash.data)
        self.assertIn(b"Diya Nair", dash.data)  # Below 75%

        # Reports filtered by month
        rep = self.client.get("/reports?department=CSE&year=2&section=A&month=2026-11")
        self.assertEqual(rep.status_code, 200)
        self.assertIn(b"100.0%", rep.data)
        self.assertIn(b"0.0%", rep.data)

        # CSV export & formula injection safety
        csv_resp = self.client.get("/reports/export?department=CSE&year=2&section=A&month=2026-11")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp.content_type)
        csv_text = csv_resp.data.decode("utf-8")
        self.assertIn("Roll Number,Student Name", csv_text)
        self.assertIn("'=FormulaName", csv_text)
        self.assertIn("100.0%", csv_text)
        self.assertIn("0.0%", csv_text)

    def test_vercel_db_path_resolution(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False):
            os.environ.pop("DATABASE_PATH", None)
            self.assertEqual(get_db_path(), "/tmp/attendance.db")

    def test_first_run_sample_seeding_and_attendance_view(self):
        seeded_db = os.path.join(self.tmp_dir.name, "seeded.db")
        seeded_app = create_app(
            {
                "TESTING": True,
                "DATABASE": seeded_db,
                "SEED_SAMPLES": True,
                "SECRET_KEY": "seed-test",
            }
        )
        client = seeded_app.test_client()
        login_resp = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=True,
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertIn(b"Attendance Overview", login_resp.data)

        att_resp = client.get("/attendance?department=CSE&year=2&section=A")
        self.assertEqual(att_resp.status_code, 200)
        self.assertIn(b"CSE2401", att_resp.data)
        self.assertIn(b"All Present", att_resp.data)
        self.assertIn(b"All Absent", att_resp.data)


if __name__ == "__main__":
    unittest.main()
