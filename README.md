# AttendOlive — Digital Student Attendance Management System

**Project:** Student Attendance Management System  
**Theme:** Education Technology / Digital Transformation  
**Author:** M. Nisanth — PromptWars x Narayana (Google for Developers, Build with AI)

A responsive, keyboard-accessible Python Flask & SQLite web application styled in an **olive green and warm beige** academic palette. It replaces manual paper registers with secure faculty login, student management, duplicate-proof daily attendance marking, automatic percentage calculation, and CSV report export.

---

## Features Implemented

1. **Secure Teacher / Admin Authentication**: Werkzeug password hashing (`generate_password_hash` / `check_password_hash`), HTTP-only session cookies, and route protection across every page except `/login`.
2. **Student Management**: Register, search (by roll number, name, or email), filter (department, year, section), edit, and delete students with unique `roll_number` enforcement.
3. **Daily Attendance Entry**: Filter by department, year, section, and date (plus one-click class pills); mark each student **Present** or **Absent** with **All Present / All Absent** shortcuts.
4. **Duplicate Prevention**: `UNIQUE(student_id, date)` constraint in SQLite; re-saving a date updates existing rows via `ON CONFLICT DO UPDATE` instead of inserting duplicates.
5. **Server-Side Validation**: Restricts attendance status strictly to `Present` or `Absent`, validates `YYYY-MM-DD` dates and `YYYY-MM` months, validates student fields, and surfaces clear *"what went wrong + how to fix"* messages.
6. **Reports & CSV Export**: Student-wise and daily breakdowns, automatic attendance percentage calculation, filters by department / year / section / month, and formula-safe CSV export.
7. **Dashboard**: Displays total students, present/absent today, overall attendance percentage, department summary, and automatic alerts for students below 75%.

---

## Project Structure

```text
.
├── app.py                  # Flask application factory, routes, validation & CSV export
├── db.py                   # SQLite schema, connection helper & first-run seeding
├── requirements.txt        # Python dependencies (Flask, Werkzeug)
├── vercel.json             # Vercel Flask deployment configuration
├── .gitignore              # Ignore caches, local DBs, and virtual environments
├── README.md               # Documentation, deployment guide & test checklist
├── templates/
│   ├── base.html           # Olive-green & beige theme, Bootstrap 5 + Google Fonts CDN
│   ├── login.html          # Faculty login page
│   ├── dashboard.html      # KPI overview & <75% shortage alerts
│   ├── students.html       # Student directory with search & filters
│   ├── student_form.html   # Add / edit student form
│   ├── attendance.html     # Class attendance entry with All Present/Absent shortcuts
│   └── reports.html        # Student-wise & daily reports + CSV export
└── tests/
    └── test_app.py         # Automated test suite covering auth, CRUD, validation & CSV
```

---

## Local Setup & Run

1. **Create and activate a virtual environment (recommended):**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Run the app:**
   ```bash
   python app.py
   ```
   Open <http://127.0.0.1:5000> in your browser.
   - Default first-run credentials: `admin` / `admin123` (seeded automatically alongside sample students).
   - To customize credentials or secret key locally, set `ADMIN_USER`, `ADMIN_PASSWORD`, and `SECRET_KEY` before starting `app.py`.

4. **Run automated tests:**
   ```bash
   python -m unittest discover -s tests -v
   ```

---

## Deploying to Vercel

This project is pre-configured for Vercel (`vercel.json` with `{"framework":"flask"}` and `app.py` exposing `app` at the project root).

1. **Push this repository** to GitHub, GitLab, or Bitbucket (or deploy directly via the Vercel CLI).
2. **Import the project in Vercel** (or run `vercel` in the project directory).
3. **Set Environment Variables** in Vercel Project Settings → Environment Variables:
   - `SECRET_KEY`: A long random secret string for signing session cookies.
   - `ADMIN_USER`: Admin/teacher login username (e.g., `admin`).
   - `ADMIN_PASSWORD`: Strong login password.
4. **Deploy.** When `VERCEL` is present in the environment, `db.py` automatically writes SQLite to `/tmp/attendance.db` and seeds the admin account and sample students on cold starts.

> **Important Note on Persistence & Scalability:**  
> Vercel serverless `/tmp` storage is ephemeral across cold starts/redeployments. For permanent production storage at scale:
> - **Backups:** Regularly export CSV reports or back up `attendance.db` when running locally/on a VPS.
> - **Database Migration Path:** Migrate `db.py` from SQLite to a managed PostgreSQL database (e.g., Neon, Supabase, or Vercel Postgres) and add an `audit_logs` table recording who modified attendance and when.

---

## Manual Verification & Test Checklist

- [ ] **Protected Routes:** Visiting `/`, `/students`, `/attendance`, `/reports`, or `/reports/export` while signed out redirects to `/login`.
- [ ] **Login & Password Hashing:** Incorrect credentials return an error; valid credentials open the Dashboard; signing out clears the session.
- [ ] **Student CRUD & Uniqueness:** Register a student, search by roll number/name, edit details, delete student, and confirm duplicate roll numbers are rejected with a clear message.
- [ ] **Attendance & Duplicate Prevention:** Load a class and date, test **All Present / All Absent**, save, then re-open the same date, flip statuses, and save again — verify records update in place without duplicates.
- [ ] **Server Validation:** Confirm invalid dates, invalid status strings, or missing required fields return HTTP 400 / error alerts.
- [ ] **Reports & CSV Export:** Filter by department/year/section/month, verify automatic percentage calculation and `<75%` flagging, and download the CSV file.
