import csv
import io
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Flask,
    Response,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from db import get_connection, get_db_path, init_db

VALID_STATUSES = {"Present", "Absent"}
DEFAULT_DEPARTMENTS = ["CSE", "ECE", "EEE", "MECH", "CIVIL", "IT", "AIDS"]
DEFAULT_YEARS = [1, 2, 3, 4]
DEFAULT_SECTIONS = ["A", "B", "C", "D"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ROLL_RE = re.compile(r"^[A-Za-z0-9_-]{2,30}$")


def parse_iso_date(value: str) -> date | None:
    """Parse a YYYY-MM-DD date string strictly, returning None if invalid."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_month(value: str) -> str | None:
    """Validate a YYYY-MM month string, returning normalized string or None."""
    if not value:
        return None
    cleaned = value.strip()
    try:
        datetime.strptime(cleaned, "%Y-%m")
        return cleaned
    except ValueError:
        return None


def safe_next_url(target: str | None) -> str:
    """Allow post-login redirect only to local relative paths."""
    if not target:
        return url_for("dashboard")
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return url_for("dashboard")
    return target


def csv_safe(value: object) -> str:
    """Neutralize leading spreadsheet formula characters in exported CSV cells."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def validate_student_form(form: dict) -> tuple[dict, list[str]]:
    """Validate and normalize student registration/edit form inputs."""
    errors: list[str] = []

    roll_number = (form.get("roll_number") or "").strip().upper()
    name = " ".join((form.get("name") or "").split())
    email = (form.get("email") or "").strip()
    department = (form.get("department") or "").strip().upper()
    year_raw = (form.get("year") or "").strip()
    section = (form.get("section") or "").strip().upper()

    if not roll_number:
        errors.append("Roll number is missing. Enter a unique identifier such as CSE2401.")
    elif not ROLL_RE.match(roll_number):
        errors.append(
            "Roll number must be 2–30 characters using only letters, digits, '-' or '_'."
        )

    if not name or len(name) < 2:
        errors.append("Student name is required. Enter the student's full name (at least 2 characters).")
    elif len(name) > 100:
        errors.append("Student name is too long. Keep it under 100 characters.")

    if email:
        if len(email) > 120 or not EMAIL_RE.match(email):
            errors.append("Email format looks invalid. Enter a valid email like name@college.edu or leave it blank.")

    if not department:
        errors.append("Department is required. Select or enter a department such as CSE or ECE.")
    elif len(department) > 20:
        errors.append("Department code is too long. Use 20 characters or fewer.")

    year_int: int | None = None
    if not year_raw:
        errors.append("Academic year is required. Choose a year between 1 and 4.")
    else:
        try:
            year_int = int(year_raw)
            if year_int < 1 or year_int > 6:
                errors.append("Academic year must be between 1 and 6. Choose a valid study year.")
        except ValueError:
            errors.append("Academic year must be a number (for example, 1, 2, 3, or 4).")

    if not section:
        errors.append("Section is required. Enter a section letter such as A or B.")
    elif len(section) > 10 or not section.isalnum():
        errors.append("Section must be 1–10 alphanumeric characters (for example, A, B, or C1).")

    cleaned = {
        "roll_number": roll_number,
        "name": name,
        "email": email or None,
        "department": department,
        "year": year_int,
        "section": section,
    }
    return cleaned, errors


def build_student_filter_clause(
    department: str = "",
    year: str = "",
    section: str = "",
    query: str = "",
) -> tuple[str, list]:
    """Build parameterized SQL WHERE clause for filtering students."""
    clauses = []
    params: list = []

    if department:
        clauses.append("s.department = ?")
        params.append(department.strip().upper())
    if year:
        try:
            clauses.append("s.year = ?")
            params.append(int(year))
        except ValueError:
            pass
    if section:
        clauses.append("s.section = ?")
        params.append(section.strip().upper())
    if query:
        like = f"%{query.strip()}%"
        clauses.append(
            "(s.roll_number LIKE ? OR s.name LIKE ? OR COALESCE(s.email, '') LIKE ?)"
        )
        params.extend([like, like, like])

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params


def get_filter_options(conn: sqlite3.Connection) -> dict:
    """Return distinct departments, years, sections, and active classes from DB."""
    dept_rows = conn.execute(
        "SELECT DISTINCT department FROM students ORDER BY department"
    ).fetchall()
    year_rows = conn.execute(
        "SELECT DISTINCT year FROM students ORDER BY year"
    ).fetchall()
    sec_rows = conn.execute(
        "SELECT DISTINCT section FROM students ORDER BY section"
    ).fetchall()
    class_rows = conn.execute(
        """
        SELECT department, year, section, COUNT(*) AS student_count
        FROM students
        GROUP BY department, year, section
        ORDER BY department, year, section
        """
    ).fetchall()

    departments = sorted({r["department"] for r in dept_rows} | set(DEFAULT_DEPARTMENTS))
    years = sorted({r["year"] for r in year_rows} | set(DEFAULT_YEARS))
    sections = sorted({r["section"] for r in sec_rows} | set(DEFAULT_SECTIONS))

    return {
        "departments": departments,
        "years": years,
        "sections": sections,
        "existing_departments": [r["department"] for r in dept_rows],
        "classes": class_rows,
    }


def query_student_reports(
    conn: sqlite3.Connection,
    department: str = "",
    year: str = "",
    section: str = "",
    month: str = "",
) -> list[dict]:
    """Compute student-wise attendance counts and percentages for the active filters."""
    where_sql, student_params = build_student_filter_clause(department, year, section)

    join_condition = "a.student_id = s.id"
    join_params: list = []
    if month:
        join_condition += " AND substr(a.date, 1, 7) = ?"
        join_params.append(month)

    sql = f"""
        SELECT
            s.id,
            s.roll_number,
            s.name,
            s.email,
            s.department,
            s.year,
            s.section,
            COUNT(a.id) AS total_classes,
            COALESCE(SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END), 0) AS present_count,
            COALESCE(SUM(CASE WHEN a.status = 'Absent' THEN 1 ELSE 0 END), 0) AS absent_count
        FROM students s
        LEFT JOIN attendance a ON {join_condition}
        {where_sql}
        GROUP BY s.id
        ORDER BY s.department, s.year, s.section, s.roll_number
    """
    rows = conn.execute(sql, join_params + student_params).fetchall()

    results = []
    for row in rows:
        total = row["total_classes"]
        present = row["present_count"]
        absent = row["absent_count"]
        pct = round((present / total) * 100, 1) if total > 0 else None
        if total == 0:
            standing = "No Records"
        elif pct < 75.0:
            standing = "Below 75%"
        else:
            standing = "Good"

        results.append(
            {
                "id": row["id"],
                "roll_number": row["roll_number"],
                "name": row["name"],
                "email": row["email"] or "",
                "department": row["department"],
                "year": row["year"],
                "section": row["section"],
                "total_classes": total,
                "present_count": present,
                "absent_count": absent,
                "percentage": pct,
                "standing": standing,
            }
        )
    return results


def query_daily_breakdown(
    conn: sqlite3.Connection,
    department: str = "",
    year: str = "",
    section: str = "",
    month: str = "",
) -> list[dict]:
    """Return date-wise attendance counts for the selected filters."""
    clauses = []
    params: list = []

    if department:
        clauses.append("s.department = ?")
        params.append(department.strip().upper())
    if year:
        try:
            clauses.append("s.year = ?")
            params.append(int(year))
        except ValueError:
            pass
    if section:
        clauses.append("s.section = ?")
        params.append(section.strip().upper())
    if month:
        clauses.append("substr(a.date, 1, 7) = ?")
        params.append(month)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"""
        SELECT
            a.date,
            COUNT(*) AS total_marked,
            SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END) AS present_count,
            SUM(CASE WHEN a.status = 'Absent' THEN 1 ELSE 0 END) AS absent_count
        FROM attendance a
        JOIN students s ON s.id = a.student_id
        {where_sql}
        GROUP BY a.date
        ORDER BY a.date DESC
        LIMIT 31
    """
    rows = conn.execute(sql, params).fetchall()
    breakdown = []
    for r in rows:
        total = r["total_marked"]
        present = r["present_count"]
        pct = round((present / total) * 100, 1) if total > 0 else 0.0
        breakdown.append(
            {
                "date": r["date"],
                "total_marked": total,
                "present_count": present,
                "absent_count": r["absent_count"],
                "percentage": pct,
            }
        )
    return breakdown


def create_app(test_config: dict | None = None) -> Flask:
    """Application factory creating and configuring the Flask app."""
    flask_app = Flask(__name__)
    flask_app.config["SECRET_KEY"] = os.environ.get(
        "SECRET_KEY", "dev-olive-beige-attendance-secret"
    )
    flask_app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
    flask_app.config["SESSION_COOKIE_HTTPONLY"] = True
    flask_app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    flask_app.config["SEED_SAMPLES"] = True

    if test_config:
        flask_app.config.update(test_config)

    db_path = get_db_path(flask_app.config.get("DATABASE"))
    flask_app.config["DATABASE"] = db_path
    init_db(db_path, seed_samples=flask_app.config.get("SEED_SAMPLES", True))

    def get_db() -> sqlite3.Connection:
        if "db" not in g:
            current_path = flask_app.config["DATABASE"]
            if not os.path.exists(current_path):
                init_db(current_path, seed_samples=flask_app.config.get("SEED_SAMPLES", True))
            g.db = get_connection(current_path)
        return g.db

    @flask_app.teardown_appcontext
    def close_db(exception: BaseException | None = None) -> None:
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @flask_app.context_processor
    def inject_globals() -> dict:
        return {
            "current_year": date.today().year,
            "today_iso": date.today().isoformat(),
            "current_user": session.get("username"),
            "current_user_name": session.get("full_name", "Faculty Admin"),
        }

    def login_required(view):
        @wraps(view)
        def wrapped_view(*args, **kwargs):
            if not session.get("user_id"):
                flash("Please sign in with your teacher or admin credentials to continue.", "warning")
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped_view

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------
    @flask_app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("user_id"):
            return redirect(url_for("dashboard"))

        username_val = ""
        if request.method == "POST":
            username_val = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""

            if not username_val or not password:
                flash(
                    "Username and password are both required. Enter your credentials and try again.",
                    "danger",
                )
                return render_template("login.html", username=username_val), 400

            conn = get_db()
            user = conn.execute(
                "SELECT id, username, password_hash, full_name FROM users WHERE username = ?",
                (username_val,),
            ).fetchone()

            if user is None or not check_password_hash(user["password_hash"], password):
                flash(
                    "Invalid username or password. Verify your credentials or check ADMIN_USER / ADMIN_PASSWORD.",
                    "danger",
                )
                return render_template("login.html", username=username_val), 401

            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["full_name"] = user["full_name"]
            flash(f"Welcome back, {user['full_name']}.", "success")
            return redirect(safe_next_url(request.args.get("next") or request.form.get("next")))

        return render_template("login.html", username=username_val)

    @flask_app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        session.clear()
        flash("You have been signed out safely.", "info")
        return redirect(url_for("login"))

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------
    @flask_app.route("/")
    @flask_app.route("/dashboard")
    @login_required
    def dashboard():
        conn = get_db()
        today_str = date.today().isoformat()

        total_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        today_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END), 0) AS present_today,
                COALESCE(SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END), 0) AS absent_today
            FROM attendance
            WHERE date = ?
            """,
            (today_str,),
        ).fetchone()
        present_today = today_row["present_today"]
        absent_today = today_row["absent_today"]
        unmarked_today = max(0, total_students - (present_today + absent_today))

        overall_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_records,
                COALESCE(SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END), 0) AS total_present
            FROM attendance
            """
        ).fetchone()
        total_records = overall_row["total_records"]
        overall_pct = (
            round((overall_row["total_present"] / total_records) * 100, 1)
            if total_records > 0
            else None
        )

        student_stats = query_student_reports(conn)
        below_75 = sorted(
            [s for s in student_stats if s["percentage"] is not None and s["percentage"] < 75.0],
            key=lambda s: (s["percentage"], s["roll_number"]),
        )

        dept_rows = conn.execute(
            """
            SELECT
                s.department,
                COUNT(DISTINCT s.id) AS student_count,
                COUNT(a.id) AS total_entries,
                COALESCE(SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END), 0) AS present_entries
            FROM students s
            LEFT JOIN attendance a ON a.student_id = s.id
            GROUP BY s.department
            ORDER BY s.department
            """
        ).fetchall()
        dept_summary = []
        for r in dept_rows:
            pct = (
                round((r["present_entries"] / r["total_entries"]) * 100, 1)
                if r["total_entries"] > 0
                else None
            )
            dept_summary.append(
                {
                    "department": r["department"],
                    "student_count": r["student_count"],
                    "percentage": pct,
                }
            )

        return render_template(
            "dashboard.html",
            total_students=total_students,
            present_today=present_today,
            absent_today=absent_today,
            unmarked_today=unmarked_today,
            overall_pct=overall_pct,
            total_records=total_records,
            below_75=below_75,
            dept_summary=dept_summary,
        )

    # ------------------------------------------------------------------
    # Student Management
    # ------------------------------------------------------------------
    @flask_app.route("/students")
    @login_required
    def students():
        conn = get_db()
        q = (request.args.get("q") or "").strip()
        department = (request.args.get("department") or "").strip().upper()
        year = (request.args.get("year") or "").strip()
        section = (request.args.get("section") or "").strip().upper()

        where_sql, params = build_student_filter_clause(department, year, section, q)
        rows = conn.execute(
            f"""
            SELECT
                s.*,
                COUNT(a.id) AS total_classes,
                COALESCE(SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END), 0) AS present_count
            FROM students s
            LEFT JOIN attendance a ON a.student_id = s.id
            {where_sql}
            GROUP BY s.id
            ORDER BY s.department, s.year, s.section, s.roll_number
            """,
            params,
        ).fetchall()

        student_list = []
        for r in rows:
            total = r["total_classes"]
            pct = round((r["present_count"] / total) * 100, 1) if total > 0 else None
            student_list.append({**dict(r), "percentage": pct})

        options = get_filter_options(conn)
        return render_template(
            "students.html",
            students=student_list,
            options=options,
            filters={"q": q, "department": department, "year": year, "section": section},
        )

    @flask_app.route("/students/add", methods=["GET", "POST"])
    @login_required
    def add_student():
        conn = get_db()
        options = get_filter_options(conn)
        form_data = {
            "roll_number": "",
            "name": "",
            "email": "",
            "department": "",
            "year": "",
            "section": "",
        }

        if request.method == "POST":
            cleaned, errors = validate_student_form(request.form)
            form_data = {
                "roll_number": cleaned["roll_number"],
                "name": cleaned["name"],
                "email": cleaned["email"] or "",
                "department": cleaned["department"],
                "year": str(cleaned["year"] or (request.form.get("year") or "").strip()),
                "section": cleaned["section"],
            }

            if errors:
                for err in errors:
                    flash(err, "danger")
                return (
                    render_template(
                        "student_form.html",
                        mode="add",
                        student=form_data,
                        options=options,
                    ),
                    400,
                )

            try:
                conn.execute(
                    """
                    INSERT INTO students (roll_number, name, email, department, year, section)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cleaned["roll_number"],
                        cleaned["name"],
                        cleaned["email"],
                        cleaned["department"],
                        cleaned["year"],
                        cleaned["section"],
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                flash(
                    f"Roll number '{cleaned['roll_number']}' already exists. Enter a unique roll number or edit the existing student.",
                    "danger",
                )
                return (
                    render_template(
                        "student_form.html",
                        mode="add",
                        student=form_data,
                        options=options,
                    ),
                    400,
                )

            flash(
                f"Registered student {cleaned['name']} ({cleaned['roll_number']}) in {cleaned['department']} Year {cleaned['year']} Sec {cleaned['section']}.",
                "success",
            )
            return redirect(url_for("students"))

        return render_template("student_form.html", mode="add", student=form_data, options=options)

    @flask_app.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_student(student_id: int):
        conn = get_db()
        existing = conn.execute(
            "SELECT * FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if existing is None:
            flash("Student record not found. It may have been deleted.", "warning")
            return redirect(url_for("students"))

        options = get_filter_options(conn)
        form_data = {
            "id": existing["id"],
            "roll_number": existing["roll_number"],
            "name": existing["name"],
            "email": existing["email"] or "",
            "department": existing["department"],
            "year": str(existing["year"]),
            "section": existing["section"],
        }

        if request.method == "POST":
            cleaned, errors = validate_student_form(request.form)
            form_data.update(
                {
                    "roll_number": cleaned["roll_number"],
                    "name": cleaned["name"],
                    "email": cleaned["email"] or "",
                    "department": cleaned["department"],
                    "year": str(cleaned["year"] or (request.form.get("year") or "").strip()),
                    "section": cleaned["section"],
                }
            )

            if errors:
                for err in errors:
                    flash(err, "danger")
                return (
                    render_template(
                        "student_form.html",
                        mode="edit",
                        student=form_data,
                        options=options,
                    ),
                    400,
                )

            try:
                conn.execute(
                    """
                    UPDATE students
                    SET roll_number = ?, name = ?, email = ?, department = ?, year = ?, section = ?
                    WHERE id = ?
                    """,
                    (
                        cleaned["roll_number"],
                        cleaned["name"],
                        cleaned["email"],
                        cleaned["department"],
                        cleaned["year"],
                        cleaned["section"],
                        student_id,
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                flash(
                    f"Another student already uses roll number '{cleaned['roll_number']}'. Choose a different roll number.",
                    "danger",
                )
                return (
                    render_template(
                        "student_form.html",
                        mode="edit",
                        student=form_data,
                        options=options,
                    ),
                    400,
                )

            flash(
                f"Updated details for {cleaned['name']} ({cleaned['roll_number']}).",
                "success",
            )
            return redirect(url_for("students"))

        return render_template("student_form.html", mode="edit", student=form_data, options=options)

    @flask_app.route("/students/<int:student_id>/delete", methods=["POST"])
    @login_required
    def delete_student(student_id: int):
        conn = get_db()
        existing = conn.execute(
            "SELECT id, roll_number, name FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if existing is None:
            flash("Student record not found; nothing was deleted.", "warning")
            return redirect(url_for("students"))

        conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
        conn.commit()
        flash(
            f"Deleted {existing['name']} ({existing['roll_number']}) and their attendance history.",
            "info",
        )
        return redirect(url_for("students"))

    # ------------------------------------------------------------------
    # Attendance Entry & Duplicate Prevention
    # ------------------------------------------------------------------
    @flask_app.route("/attendance", methods=["GET", "POST"])
    @login_required
    def attendance():
        conn = get_db()
        options = get_filter_options(conn)

        if request.method == "POST":
            department = (request.form.get("department") or "").strip().upper()
            year = (request.form.get("year") or "").strip()
            section = (request.form.get("section") or "").strip().upper()
            date_raw = (request.form.get("date") or "").strip()

            parsed_date = parse_iso_date(date_raw)
            if parsed_date is None:
                flash(
                    "Invalid attendance date. Choose a valid calendar date in YYYY-MM-DD format.",
                    "danger",
                )
                return redirect(
                    url_for(
                        "attendance",
                        department=department,
                        year=year,
                        section=section,
                    )
                )

            date_str = parsed_date.isoformat()
            raw_ids = request.form.getlist("student_ids")
            if not raw_ids:
                flash(
                    "No students were submitted. Select a class with enrolled students before saving.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "attendance",
                        department=department,
                        year=year,
                        section=section,
                        date=date_str,
                    )
                )

            try:
                student_ids = [int(sid) for sid in raw_ids]
            except ValueError:
                flash("Invalid student ID submitted. Reload the class list and try again.", "danger")
                return redirect(url_for("attendance", department=department, year=year, section=section, date=date_str))

            placeholders = ",".join("?" for _ in student_ids)
            db_students = conn.execute(
                f"SELECT id, roll_number, name FROM students WHERE id IN ({placeholders})",
                student_ids,
            ).fetchall()
            student_map = {row["id"]: row for row in db_students}

            if len(student_map) != len(set(student_ids)):
                flash(
                    "One or more selected students no longer exist. Reload the class roster and try again.",
                    "danger",
                )
                return redirect(
                    url_for(
                        "attendance",
                        department=department,
                        year=year,
                        section=section,
                        date=date_str,
                    )
                )

            entries: list[tuple[int, str, str, str]] = []
            marked_by = session.get("username", "admin")
            for sid in student_ids:
                status = (request.form.get(f"status_{sid}") or "").strip()
                if status not in VALID_STATUSES:
                    stu = student_map[sid]
                    flash(
                        f"Invalid attendance status for {stu['name']} ({stu['roll_number']}). Select either Present or Absent for every student.",
                        "danger",
                    )
                    return redirect(
                        url_for(
                            "attendance",
                            department=department,
                            year=year,
                            section=section,
                            date=date_str,
                        )
                    )
                entries.append((sid, date_str, status, marked_by))

            existing_rows = conn.execute(
                f"SELECT student_id FROM attendance WHERE date = ? AND student_id IN ({placeholders})",
                [date_str] + student_ids,
            ).fetchall()
            existing_ids = {r["student_id"] for r in existing_rows}

            conn.executemany(
                """
                INSERT INTO attendance (student_id, date, status, marked_by, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(student_id, date) DO UPDATE SET
                    status = excluded.status,
                    marked_by = excluded.marked_by,
                    updated_at = CURRENT_TIMESTAMP
                """,
                entries,
            )
            conn.commit()

            updated_count = sum(1 for sid, *_ in entries if sid in existing_ids)
            inserted_count = len(entries) - updated_count
            present_count = sum(1 for _, _, status, _ in entries if status == "Present")
            absent_count = len(entries) - present_count

            flash(
                f"Saved attendance for {date_str}: {present_count} Present, {absent_count} Absent "
                f"({inserted_count} new, {updated_count} updated without duplicates).",
                "success",
            )
            return redirect(
                url_for(
                    "attendance",
                    department=department,
                    year=year,
                    section=section,
                    date=date_str,
                )
            )

        # GET: load filter selection & matching students
        department = (request.args.get("department") or "").strip().upper()
        year = (request.args.get("year") or "").strip()
        section = (request.args.get("section") or "").strip().upper()
        date_raw = (request.args.get("date") or date.today().isoformat()).strip()

        parsed_date = parse_iso_date(date_raw)
        if parsed_date is None:
            flash(
                f"'{date_raw}' is not a valid date. Showing today's date instead (use YYYY-MM-DD).",
                "danger",
            )
            parsed_date = date.today()
        date_str = parsed_date.isoformat()

        class_selected = bool(department and year and section)
        roster = []
        existing_count = 0

        if class_selected:
            where_sql, params = build_student_filter_clause(department, year, section)
            roster_rows = conn.execute(
                f"""
                SELECT s.*, a.status AS existing_status, a.updated_at AS existing_updated_at
                FROM students s
                LEFT JOIN attendance a
                    ON a.student_id = s.id AND a.date = ?
                {where_sql}
                ORDER BY s.roll_number
                """,
                [date_str] + params,
            ).fetchall()
            for r in roster_rows:
                if r["existing_status"] is not None:
                    existing_count += 1
                roster.append(dict(r))

        return render_template(
            "attendance.html",
            options=options,
            filters={
                "department": department,
                "year": year,
                "section": section,
                "date": date_str,
            },
            class_selected=class_selected,
            roster=roster,
            existing_count=existing_count,
        )

    # ------------------------------------------------------------------
    # Reports & CSV Export
    # ------------------------------------------------------------------
    @flask_app.route("/reports")
    @login_required
    def reports():
        conn = get_db()
        options = get_filter_options(conn)

        department = (request.args.get("department") or "").strip().upper()
        year = (request.args.get("year") or "").strip()
        section = (request.args.get("section") or "").strip().upper()
        month_raw = (request.args.get("month") or "").strip()

        month = ""
        if month_raw:
            parsed_month = parse_month(month_raw)
            if parsed_month is None:
                flash(
                    f"Month filter '{month_raw}' is invalid. Select a month in YYYY-MM format.",
                    "danger",
                )
            else:
                month = parsed_month

        student_reports = query_student_reports(conn, department, year, section, month)
        daily_breakdown = query_daily_breakdown(conn, department, year, section, month)

        total_present = sum(s["present_count"] for s in student_reports)
        total_classes = sum(s["total_classes"] for s in student_reports)
        overall_pct = (
            round((total_present / total_classes) * 100, 1) if total_classes > 0 else None
        )
        below_75_count = sum(
            1 for s in student_reports if s["percentage"] is not None and s["percentage"] < 75.0
        )

        return render_template(
            "reports.html",
            options=options,
            filters={
                "department": department,
                "year": year,
                "section": section,
                "month": month,
            },
            student_reports=student_reports,
            daily_breakdown=daily_breakdown,
            summary={
                "student_count": len(student_reports),
                "total_entries": total_classes,
                "overall_pct": overall_pct,
                "below_75_count": below_75_count,
            },
        )

    @flask_app.route("/reports/export")
    @login_required
    def export_reports_csv():
        conn = get_db()
        department = (request.args.get("department") or "").strip().upper()
        year = (request.args.get("year") or "").strip()
        section = (request.args.get("section") or "").strip().upper()
        month_raw = (request.args.get("month") or "").strip()

        month = parse_month(month_raw) or ""
        if month_raw and not month:
            flash(
                f"Cannot export: '{month_raw}' is not a valid month (use YYYY-MM).",
                "danger",
            )
            return redirect(url_for("reports"))

        rows = query_student_reports(conn, department, year, section, month)

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Roll Number",
                "Student Name",
                "Email",
                "Department",
                "Year",
                "Section",
                "Total Classes",
                "Present",
                "Absent",
                "Attendance %",
                "Standing",
                "Month Filter",
            ]
        )
        for item in rows:
            pct_str = f"{item['percentage']:.1f}%" if item["percentage"] is not None else "N/A"
            writer.writerow(
                [
                    csv_safe(item["roll_number"]),
                    csv_safe(item["name"]),
                    csv_safe(item["email"]),
                    csv_safe(item["department"]),
                    item["year"],
                    csv_safe(item["section"]),
                    item["total_classes"],
                    item["present_count"],
                    item["absent_count"],
                    pct_str,
                    item["standing"],
                    month or "All Months",
                ]
            )

        scope_parts = [
            p for p in (department, f"Y{year}" if year else "", section, month) if p
        ]
        suffix = "_".join(scope_parts) if scope_parts else "all"
        filename = f"attendance_report_{suffix}.csv"

        return Response(
            output.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return flask_app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
