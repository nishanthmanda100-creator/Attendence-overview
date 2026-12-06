import os
import sqlite3
from datetime import date, timedelta
from werkzeug.security import generate_password_hash


def get_db_path(configured_path: str | None = None) -> str:
    """Resolve the SQLite database path for local, test, or Vercel environments."""
    if configured_path:
        return configured_path
    env_path = os.environ.get("DATABASE_PATH")
    if env_path:
        return env_path
    if os.environ.get("VERCEL"):
        return "/tmp/attendance.db"
    base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "attendance.db")


def get_connection(db_path: str) -> sqlite3.Connection:
    """Open a SQLite connection with row access and foreign keys enabled."""
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str, seed_samples: bool = True) -> None:
    """Create database tables, indexes, and initial seed records if empty."""
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL DEFAULT 'Administrator',
                role TEXT NOT NULL DEFAULT 'admin',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                roll_number TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                email TEXT,
                department TEXT NOT NULL,
                year INTEGER NOT NULL CHECK (year BETWEEN 1 AND 6),
                section TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('Present', 'Absent')),
                marked_by TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
                UNIQUE (student_id, date)
            );

            CREATE INDEX IF NOT EXISTS idx_students_class
                ON students (department, year, section);
            CREATE INDEX IF NOT EXISTS idx_attendance_date
                ON attendance (date);
            CREATE INDEX IF NOT EXISTS idx_attendance_student
                ON attendance (student_id);
            """
        )

        admin_user = os.environ.get("ADMIN_USER", "admin").strip() or "admin"
        admin_password = os.environ.get("ADMIN_PASSWORD", "admin123")

        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count == 0:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, full_name, role)
                VALUES (?, ?, ?, ?)
                """,
                (admin_user, generate_password_hash(admin_password), "Faculty Admin", "admin"),
            )

        if seed_samples:
            student_count = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            if student_count == 0:
                sample_students = [
                    ("CSE2401", "Aarav Sharma", "aarav.sharma@college.edu", "CSE", 2, "A"),
                    ("CSE2402", "Diya Nair", "diya.nair@college.edu", "CSE", 2, "A"),
                    ("CSE2403", "Karthik Reddy", "karthik.reddy@college.edu", "CSE", 2, "A"),
                    ("CSE2404", "Meera Krishnan", "meera.k@college.edu", "CSE", 2, "A"),
                    ("ECE2401", "Rohan Verma", "rohan.verma@college.edu", "ECE", 2, "B"),
                    ("ECE2402", "Sneha Iyer", "sneha.iyer@college.edu", "ECE", 2, "B"),
                    ("AIDS3401", "Vikram Patel", "vikram.patel@college.edu", "AIDS", 3, "A"),
                    ("AIDS3402", "Ananya Das", "ananya.das@college.edu", "AIDS", 3, "A"),
                ]
                conn.executemany(
                    """
                    INSERT INTO students (roll_number, name, email, department, year, section)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    sample_students,
                )

                # Seed 4 recent days of attendance so dashboard and reports work out of the box
                today = date.today()
                dates = [(today - timedelta(days=offset)).isoformat() for offset in (3, 2, 1, 0)]
                rows = conn.execute("SELECT id, roll_number FROM students ORDER BY id").fetchall()

                # Deterministic pattern creating both >=75% and <75% examples
                patterns = {
                    "CSE2401": ["Present", "Present", "Present", "Present"],
                    "CSE2402": ["Present", "Present", "Absent", "Present"],
                    "CSE2403": ["Absent", "Present", "Absent", "Absent"],
                    "CSE2404": ["Present", "Absent", "Present", "Present"],
                    "ECE2401": ["Present", "Present", "Present", "Absent"],
                    "ECE2402": ["Absent", "Absent", "Present", "Absent"],
                    "AIDS3401": ["Present", "Present", "Present", "Present"],
                    "AIDS3402": ["Present", "Absent", "Absent", "Present"],
                }

                attendance_seed = []
                for student in rows:
                    statuses = patterns.get(student["roll_number"], ["Present"] * 4)
                    for day_str, status in zip(dates, statuses):
                        attendance_seed.append((student["id"], day_str, status, admin_user))

                conn.executemany(
                    """
                    INSERT OR IGNORE INTO attendance (student_id, date, status, marked_by)
                    VALUES (?, ?, ?, ?)
                    """,
                    attendance_seed,
                )

        conn.commit()
    finally:
        conn.close()
