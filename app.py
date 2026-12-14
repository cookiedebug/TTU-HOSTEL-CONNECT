import math
import os
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "instance" / "accommodation.db"
UPLOAD_ROOT = BASE_DIR / "static" / "uploads"
ALLOWED_PHOTO_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".webm", ".mov"}
MAX_PHOTO_BYTES = 16 * 1024 * 1024
DEFAULT_COVER = "offline-cover.svg"

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("HOSTELCONNECT_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get(
    "HOSTELCONNECT_SESSION_COOKIE_SECURE", ""
).lower() in {"1", "true", "yes"}
app.config["NAIL_FRONTEND_ORIGINS"] = {
    origin.strip()
    for origin in os.environ.get(
        "HOSTELCONNECT_NAIL_ORIGINS",
        "http://127.0.0.1:3000,http://localhost:3000",
    ).split(",")
    if origin.strip()
}
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
APP_NAME = "TTU Hostel Connect"
APP_SLOGAN = "Student accommodation in Takoradi"
TTU_NAME = "Takoradi Technical University"
PHC_EMAIL = os.environ.get("HOSTELCONNECT_PHC_EMAIL", "phc@ttu-hostelconnect.local").strip().lower()
PHC_PASSWORD = os.environ.get("HOSTELCONNECT_PHC_PASSWORD", "PHCdemo123!")

REGIONS = [
    "Western Region",
]

UNIVERSITIES = [
    {"name": "Takoradi Technical University", "region": "Western Region", "city": "Takoradi"},
]

UNIVERSITY_NAMES = [u["name"] for u in UNIVERSITIES]
UNIVERSITIES_BY_REGION = {
    region: [u["name"] for u in UNIVERSITIES if u["region"] == region]
    for region in REGIONS
}
UNIVERSITY_LOOKUP = {u["name"]: u for u in UNIVERSITIES}

REGION_ALIASES = {
    "Greater Accra": "Greater Accra Region",
    "Ashanti": "Ashanti Region",
    "Central": "Central Region",
    "Eastern": "Eastern Region",
    "Western": "Western Region",
    "Volta": "Volta Region",
    "Northern": "Northern Region",
    "Upper East": "Upper East Region",
    "Upper West": "Upper West Region",
    "Bono": "Bono Region",
}


def get_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _has_column(db, table, column):
    cols = [row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()]
    return column in cols


def migrate_db(db):
    had_occupied_rooms = _has_column(db, "rooms", "occupied_rooms")
    if not _has_column(db, "hostels", "university"):
        db.execute("ALTER TABLE hostels ADD COLUMN university TEXT")
    for column, definition in (
        ("source_url", "TEXT"),
        ("price_note", "TEXT"),
        ("is_directory", "INTEGER NOT NULL DEFAULT 0"),
        ("area", "TEXT"),
        ("contact_phone", "TEXT"),
        ("contact_email", "TEXT"),
        ("rules", "TEXT"),
        ("updated_at", "TEXT"),
        ("view_count", "INTEGER NOT NULL DEFAULT 0"),
        ("call_clicks", "INTEGER NOT NULL DEFAULT 0"),
        ("whatsapp_clicks", "INTEGER NOT NULL DEFAULT 0"),
        ("last_viewed_at", "TEXT"),
        ("verified_at", "TEXT"),
    ):
        if not _has_column(db, "hostels", column):
            db.execute(f"ALTER TABLE hostels ADD COLUMN {column} {definition}")
    for column, definition in (
        ("room_label", "TEXT NOT NULL DEFAULT ''"),
        ("price_period", "TEXT NOT NULL DEFAULT 'month'"),
        ("description", "TEXT"),
        ("occupied_rooms", "INTEGER NOT NULL DEFAULT 0"),
        ("updated_at", "TEXT"),
    ):
        if not _has_column(db, "rooms", column):
            db.execute(f"ALTER TABLE rooms ADD COLUMN {column} {definition}")
    if not _has_column(db, "users", "approval_status"):
        db.execute("ALTER TABLE users ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved'")
    if not _has_column(db, "users", "gender"):
        db.execute("ALTER TABLE users ADD COLUMN gender TEXT NOT NULL DEFAULT 'male'")
    if not _has_column(db, "hostels", "approval_status"):
        db.execute("ALTER TABLE hostels ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved'")
    if not _has_column(db, "photos", "room_id"):
        db.execute("ALTER TABLE photos ADD COLUMN room_id INTEGER")
    if not _has_column(db, "photos", "media_type"):
        db.execute("ALTER TABLE photos ADD COLUMN media_type TEXT NOT NULL DEFAULT 'image'")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS complaints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER,
            hostel_id INTEGER,
            student_name TEXT NOT NULL,
            student_email TEXT NOT NULL,
            student_phone TEXT NOT NULL,
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL,
            acknowledged_at TEXT,
            FOREIGN KEY(student_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE SET NULL
        );
    """)

    bookings_info = db.execute("PRAGMA table_info(bookings)").fetchall()
    booking_has_student_not_null = any(col[1] == "student_id" and col[3] == 1 for col in bookings_info)
    if booking_has_student_not_null:
        guest_id = ensure_guest_student(db)
        db.execute("ALTER TABLE bookings RENAME TO bookings_legacy")
        db.executescript("""
            CREATE TABLE bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                hostel_id INTEGER,
                student_id INTEGER,
                booking_reference TEXT UNIQUE,
                student_name TEXT,
                student_phone TEXT,
                student_email TEXT,
                rooms_requested INTEGER NOT NULL DEFAULT 1,
                move_in_date TEXT,
                payment_period TEXT,
                message TEXT,
                amount REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','paid','cancelled','approved','rejected')),
                payment_reference TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE,
                FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES users(id) ON DELETE SET NULL
            );
        """)
        db.execute(
            """INSERT INTO bookings (
                id, room_id, hostel_id, student_id, booking_reference, student_name, student_phone,
                student_email, rooms_requested, move_in_date, payment_period, message, amount,
                status, payment_reference, created_at, updated_at
            )
            SELECT
                id,
                room_id,
                (SELECT r.hostel_id FROM rooms r WHERE r.id = bookings_legacy.room_id),
                COALESCE(student_id, ?),
                NULL,
                NULL,
                NULL,
                NULL,
                1,
                NULL,
                NULL,
                NULL,
                amount,
                status,
                payment_reference,
                created_at,
                created_at
            FROM bookings_legacy""",
            (guest_id,),
        )
        db.execute("DROP TABLE bookings_legacy")

    if not _has_column(db, "bookings", "booking_reference"):
        db.execute("ALTER TABLE bookings ADD COLUMN booking_reference TEXT")
    if not _has_column(db, "bookings", "hostel_id"):
        db.execute("ALTER TABLE bookings ADD COLUMN hostel_id INTEGER")
    for column, definition in (
        ("student_name", "TEXT"),
        ("student_phone", "TEXT"),
        ("student_email", "TEXT"),
        ("rooms_requested", "INTEGER NOT NULL DEFAULT 1"),
        ("move_in_date", "TEXT"),
        ("payment_period", "TEXT"),
        ("message", "TEXT"),
        ("updated_at", "TEXT"),
    ):
        if not _has_column(db, "bookings", column):
            db.execute(f"ALTER TABLE bookings ADD COLUMN {column} {definition}")
    db.execute("UPDATE bookings SET hostel_id=(SELECT r.hostel_id FROM rooms r WHERE r.id=bookings.room_id) WHERE hostel_id IS NULL")
    for booking in db.execute("SELECT * FROM bookings WHERE booking_reference IS NULL OR booking_reference='' ORDER BY id").fetchall():
        hostel = db.execute("SELECT h.name FROM hostels h JOIN rooms r ON r.hostel_id=h.id WHERE r.id=?", (booking["room_id"],)).fetchone()
        hostel_name = (hostel["name"] if hostel else "HOSTEL")
        ref = generate_booking_reference(db, hostel_name)
        db.execute(
            """UPDATE bookings SET booking_reference=?,
               student_name=COALESCE(student_name, 'Guest Student'),
               student_phone=COALESCE(student_phone, ''),
               student_email=COALESCE(student_email, ''),
               rooms_requested=COALESCE(rooms_requested, 1),
               payment_period=COALESCE(payment_period, 'semester'),
               updated_at=COALESCE(updated_at, created_at)
               WHERE id=?""",
            (ref, booking["id"]),
        )
    for booking in db.execute(
        "SELECT id, room_id, booking_reference, payment_reference FROM bookings"
    ).fetchall():
        parts = (booking["booking_reference"] or "").split("-")
        is_predictable_reference = (
            len(parts) == 3
            and len(parts[0]) == 2
            and parts[0].isalpha()
            and len(parts[1]) == 4
            and parts[1].isdigit()
            and parts[2].isdigit()
        )
        if not is_predictable_reference:
            continue
        hostel = db.execute(
            "SELECT h.name FROM hostels h JOIN rooms r ON r.hostel_id=h.id WHERE r.id=?",
            (booking["room_id"],),
        ).fetchone()
        ref = generate_booking_reference(db, hostel["name"] if hostel else "HOSTEL")
        db.execute(
            """UPDATE bookings SET booking_reference=?,
               payment_reference=CASE WHEN payment_reference=? THEN ? ELSE payment_reference END
               WHERE id=?""",
            (ref, booking["booking_reference"], ref, booking["id"]),
        )
    if not had_occupied_rooms:
        db.execute("UPDATE rooms SET occupied_rooms=MAX(total_rooms-available_rooms, 0)")
    for old, new in REGION_ALIASES.items():
        db.execute("UPDATE hostels SET region=? WHERE region=?", (new, old))
    db.execute(
        """UPDATE users SET email=REPLACE(email, '@staygh.local', '@hostelconnect.local')
           WHERE email LIKE '%@staygh.local'"""
    )
    db.commit()


def ensure_guest_student(db):
    guest_email = "guest@hostelconnect.local"
    guest = db.execute("SELECT id FROM users WHERE email=?", (guest_email,)).fetchone()
    if guest:
        return guest["id"]
    cursor = db.execute(
        """INSERT INTO users (full_name, email, password_hash, role, institution, phone, gender, created_at, approval_status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ("Guest Student", guest_email, generate_password_hash(str(uuid.uuid4())), "student", "", "", "male", now(), "approved"),
    )
    return cursor.lastrowid


def generate_booking_reference(db, hostel_name):
    prefix = "".join(ch for ch in (hostel_name or "HOSTEL").upper() if ch.isalpha())[:2] or "PH"
    prefix = (prefix + "H")[:2]
    year = datetime.now(timezone.utc).strftime("%Y")
    while True:
        reference = f"{prefix}-{year}-R{secrets.token_hex(16)}"
        if not db.execute(
            "SELECT 1 FROM bookings WHERE booking_reference=?",
            (reference,),
        ).fetchone():
            return reference


def init_db():
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('student','manager','admin')),
        institution TEXT,
        phone TEXT,
        gender TEXT NOT NULL DEFAULT 'male',
        created_at TEXT NOT NULL,
        approval_status TEXT NOT NULL DEFAULT 'approved'
    );

    CREATE TABLE IF NOT EXISTS hostels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        manager_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        description TEXT,
        region TEXT NOT NULL,
        city TEXT NOT NULL,
        address TEXT,
        latitude REAL,
        longitude REAL,
        facilities TEXT,
        area TEXT,
        contact_phone TEXT,
        contact_email TEXT,
        rules TEXT,
        image_url TEXT,
        verified INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        university TEXT,
        source_url TEXT,
        price_note TEXT,
        is_directory INTEGER NOT NULL DEFAULT 0,
        approval_status TEXT NOT NULL DEFAULT 'approved',
        updated_at TEXT,
        FOREIGN KEY(manager_id) REFERENCES users(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hostel_id INTEGER NOT NULL,
        room_type TEXT NOT NULL,
        price REAL NOT NULL,
        room_label TEXT NOT NULL DEFAULT '',
        price_period TEXT NOT NULL DEFAULT 'month',
        description TEXT,
        total_rooms INTEGER NOT NULL DEFAULT 1,
        available_rooms INTEGER NOT NULL DEFAULT 1,
        occupied_rooms INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT,
        FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS bookings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id INTEGER NOT NULL,
        hostel_id INTEGER,
        student_id INTEGER,
        booking_reference TEXT UNIQUE,
        student_name TEXT,
        student_phone TEXT,
        student_email TEXT,
        rooms_requested INTEGER NOT NULL DEFAULT 1,
        move_in_date TEXT,
        payment_period TEXT,
        message TEXT,
        amount REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','paid','cancelled','approved','rejected')),
        payment_reference TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT,
        FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE,
        FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE,
        FOREIGN KEY(student_id) REFERENCES users(id) ON DELETE SET NULL
    );

    CREATE TABLE IF NOT EXISTS favorites (
        student_id INTEGER NOT NULL,
        hostel_id INTEGER NOT NULL,
        PRIMARY KEY(student_id, hostel_id),
        FOREIGN KEY(student_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hostel_id INTEGER NOT NULL,
        reporter_id INTEGER,
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        created_at TEXT NOT NULL,
        FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE,
        FOREIGN KEY(reporter_id) REFERENCES users(id) ON DELETE SET NULL
    );

    CREATE TABLE IF NOT EXISTS photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL,
        hostel_id INTEGER,
        path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        room_id INTEGER,
        FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY(hostel_id) REFERENCES hostels(id) ON DELETE CASCADE,
        FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS price_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id INTEGER NOT NULL,
        price REAL NOT NULL,
        price_period TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE
    );
    """)
    migrate_db(db)

    demo = [
        ("System Admin", "admin@hostelconnect.local", "admin123", "admin", None, "0200000000"),
        ("Private Hostel Coordinator", PHC_EMAIL, PHC_PASSWORD, "manager", TTU_NAME, "0200000001"),
        ("Demo Student", "student@hostelconnect.local", "student123", "student", TTU_NAME, "0200000002")
    ]
    for name, email, pw, role, institution, phone in demo:
        if not db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            db.execute("""INSERT INTO users
                (full_name,email,password_hash,role,institution,phone,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (name, email, generate_password_hash(pw), role, institution, phone, now()))
    db.commit()

    db.close()


def seed_hostels(db, manager_id):
    legacy_hostels = [
        ("Sunrise Hostel", "Comfortable student accommodation close to Legon campus.",
         "Greater Accra Region", "Accra", "Legon", "University of Ghana (Legon)",
         "Wi-Fi, Furnished, Security, Parking, Study Area",
         "https://images.unsplash.com/photo-1560185008-b033106af5c3?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 800, 20, 12), ("Double", 600, 15, 8), ("Shared", 450, 10, 5)]),
        ("Campus View Hostel", "Modern rooms a short ride from KNUST.",
         "Ashanti Region", "Kumasi", "Ayeduase", "Kwame Nkrumah University of Science and Technology (KNUST)",
         "Wi-Fi, AC, Laundry, Kitchen, Security",
         "https://images.unsplash.com/photo-1555854877-bab0e564b8d5?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 750, 18, 10), ("Double", 550, 14, 6)]),
        ("Coastal Student Lodge", "Student-friendly rooms near UCC.",
         "Central Region", "Cape Coast", "Cape Coast", "University of Cape Coast (UCC)",
         "Wi-Fi, Water, Security, Study Area",
         "https://images.unsplash.com/photo-1522708323590-d24dbb6b0267?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 650, 12, 7), ("Shared", 400, 10, 4)]),
        ("Winneba Garden Hostel", "Quiet lodge serving UEW students.",
         "Central Region", "Winneba", "North Campus Road", "University of Education, Winneba (UEW)",
         "Wi-Fi, Security, Kitchen, Study Area",
         "https://images.unsplash.com/photo-1502672260266-1c1ef2d93688?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 580, 10, 5), ("Double", 430, 8, 3)]),
        ("Ho Health Lodge", "Rooms near UHAS for health science students.",
         "Volta Region", "Ho", "Sokode", "University of Health and Allied Sciences (UHAS)",
         "Wi-Fi, Water, Security, Study Area",
         "https://images.unsplash.com/photo-1493809842364-78817add7ffb?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 620, 8, 4), ("Shared", 380, 12, 8)]),
        ("Tamale Scholar Hostel", "Affordable rooms close to UDS.",
         "Northern Region", "Tamale", "Nyankpala Road", "University for Development Studies (UDS)",
         "Wi-Fi, Security, Water, Kitchen",
         "https://images.unsplash.com/photo-1560448204-e02f11c3d0e2?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 500, 14, 9), ("Shared", 320, 16, 11)]),
        ("Tarkwa Miners Hostel", "Convenient stay for UMaT students.",
         "Western Region", "Tarkwa", "Campus Junction", "University of Mines and Technology (UMaT)",
         "Wi-Fi, Security, Parking, Water",
         "https://images.unsplash.com/photo-1522708323590-d24dbb6b0267?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 700, 10, 6), ("Double", 480, 8, 2)]),
        ("Sunyani Energy Lodge", "Hostel near UENR with study spaces.",
         "Bono Region", "Sunyani", "Fiapre", "University of Energy and Natural Resources (UENR)",
         "Wi-Fi, Laundry, Security, Kitchen",
         "https://images.unsplash.com/photo-1505693416388-ac5ce068fe85?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 560, 9, 5), ("Shared", 350, 10, 7)]),
        ("GIMPA Green Hostel", "Verified rooms around GIMPA.",
         "Greater Accra Region", "Accra", "Achimota", "Ghana Institute of Management and Public Administration (GIMPA)",
         "Wi-Fi, Furnished, Security, Study Area",
         "https://images.unsplash.com/photo-1560185127-6ed189bf61c9?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 900, 8, 3), ("Double", 680, 6, 2)]),
        ("Koforidua Tech Lodge", "Rooms for Koforidua Technical University students.",
         "Eastern Region", "Koforidua", "Poly Junction", "Koforidua Technical University",
         "Wi-Fi, Water, Security, Kitchen",
         "https://images.unsplash.com/photo-1484154218962-a197022b5858?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 540, 12, 8), ("Shared", 330, 14, 10)]),
        ("Ashesi Hill Hostel", "Student housing near Ashesi University.",
         "Eastern Region", "Berekuso", "Berekuso Hills", "Ashesi University",
         "Wi-Fi, AC, Security, Study Area, Shuttle",
         "https://images.unsplash.com/photo-1502672023488-70e2348dfbdd?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 1200, 6, 2), ("Double", 850, 8, 4)]),
        ("Wa Scholars Court", "Available rooms close to SDD-UBIDS.",
         "Upper West Region", "Wa", "University Road", "Simon Diedong Dombo University of Business and Integrated Development Studies (SDD-UBIDS)",
         "Wi-Fi, Security, Water, Kitchen",
         "https://images.unsplash.com/photo-1522771739844-6a9f6d5f14af?auto=format&fit=crop&w=900&q=80", 1,
         [("Single", 480, 10, 6), ("Shared", 300, 12, 9)]),
    ]
    existing = {row["name"]: row["id"] for row in db.execute("SELECT id, name FROM hostels").fetchall()}
    for item in legacy_hostels:
        name, desc, region, city, address, university, facilities, image, verified, rooms = item
        if name not in existing:
            cur = db.execute(
                """INSERT INTO hostels
                (manager_id,name,description,region,city,address,university,facilities,image_url,verified,created_at,is_directory)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,0)""",
                (manager_id, name, desc, region, city, address, university, facilities, image, verified, now()),
            )
            hid = cur.lastrowid
            for room_type, price, total_rooms, available_rooms in rooms:
                db.execute(
                    "INSERT INTO rooms (hostel_id, room_type, price, total_rooms, available_rooms) VALUES (?, ?, ?, ?, ?)",
                    (hid, room_type, price, total_rooms, available_rooms),
                )
    ug_fee_source = "https://www.ug.edu.gh/aad/sites/academic.ug.edu.gh/files/2025-12/2025_26_Traditional_Halls_Fees.pdf"
    htu_source = "https://htu.edu.gh/2026-2027-fees-schedule/"
    gcu_source = "https://www.gcu.edu.gh/admissions/accommodation"
    listings = [
        {"name":"Frontline Apartment","image_url":"https://getrooms.co/wp-content/uploads/2022/10/frontline-apartment1-scaled-1.jpg","description":"Student accommodation in Ayeduase near KNUST. The provider lists shared rooms with en-suite facilities, Wi-Fi, and a shared kitchen with free gas.","region":"Ashanti Region","city":"Kumasi","address":"Ayeduase, near KNUST","university":"Kwame Nkrumah University of Science and Technology (KNUST)","facilities":"En suite, Wi-Fi, Shared kitchen, Free gas","source_url":"https://frontlinehostel.com/room-prices/","price_note":"Provider's published 2026/27 academic-year rates. The 3-in-1 option is limited; check current availability and eligibility with Frontline.","rooms":[("Shared","3-in-1",4300,"per academic year"),("Shared","4-in-1",3600,"per academic year")]},
        {"name":"Legon Hall","description":"University of Ghana traditional residence. Published rates below are the local-student charges from the university's 2025/26 schedule; newer rates were not available in the source checked.","region":"Greater Accra Region","city":"Accra","address":"University of Ghana, Legon","university":"University of Ghana (Legon)","facilities":"University residence, Shared facility","source_url":ug_fee_source,"price_note":"Official UG schedule for 2025/26: GHâ‚µ1,250 per semester for local freshers and GHâ‚µ1,125 for continuing local students. Confirm 2026/27 rates and bed allocation with UG.","rooms":[("Shared","Local fresher rate",1250,"per semester (2025/26)"),("Shared","Continuing local rate",1125,"per semester (2025/26)")]},
        {"name":"Akuafo Hall","image_url":"https://univers.ug.edu.gh/storage/2023/03/photo1677878971-1.jpeg","description":"University of Ghana traditional residence. Published rates below are the local-student charges from the university's 2025/26 schedule; newer rates were not available in the source checked.","region":"Greater Accra Region","city":"Accra","address":"University of Ghana, Legon","university":"University of Ghana (Legon)","facilities":"University residence, Shared facility","source_url":ug_fee_source,"price_note":"Official UG schedule for 2025/26: GHâ‚µ1,250 per semester for local freshers and GHâ‚µ1,125 for continuing local students. Confirm 2026/27 rates and bed allocation with UG.","rooms":[("Shared","Local fresher rate",1250,"per semester (2025/26)"),("Shared","Continuing local rate",1125,"per semester (2025/26)")]},
        {"name":"Commonwealth Hall","image_url":"https://www.ug.edu.gh/sites/default/files/2024-06/0J9A8523.jpg","description":"University of Ghana traditional residence. Published rates below are the local-student charges from the university's 2025/26 schedule; newer rates were not available in the source checked.","region":"Greater Accra Region","city":"Accra","address":"University of Ghana, Legon","university":"University of Ghana (Legon)","facilities":"University residence, Shared facility","source_url":ug_fee_source,"price_note":"Official UG schedule for 2025/26: GHâ‚µ1,250 per semester for local freshers and GHâ‚µ1,125 for continuing local students. Confirm 2026/27 rates and bed allocation with UG.","rooms":[("Shared","Local fresher rate",1250,"per semester (2025/26)"),("Shared","Continuing local rate",1125,"per semester (2025/26)")]},
        {"name":"Volta Hall","description":"University of Ghana traditional residence. Published rates below are the local-student charges from the university's 2025/26 schedule; newer rates were not available in the source checked.","region":"Greater Accra Region","city":"Accra","address":"University of Ghana, Legon","university":"University of Ghana (Legon)","facilities":"University residence, Shared facility","source_url":ug_fee_source,"price_note":"Official UG schedule for 2025/26: GHâ‚µ1,250 per semester for local freshers and GHâ‚µ1,125 for continuing local students. Confirm 2026/27 rates and bed allocation with UG.","rooms":[("Shared","Local fresher rate",1250,"per semester (2025/26)"),("Shared","Continuing local rate",1125,"per semester (2025/26)")]},
        {"name":"Mensah Sarbah Hall","image_url":"https://msh.ug.edu.gh/wp-content/uploads/2023/11/1-1.png","description":"University of Ghana traditional residence. Published rates below are the local-student charges from the university's 2025/26 schedule; newer rates were not available in the source checked.","region":"Greater Accra Region","city":"Accra","address":"University of Ghana, Legon","university":"University of Ghana (Legon)","facilities":"University residence, Shared facility","source_url":ug_fee_source,"price_note":"Official UG schedule for 2025/26: GHâ‚µ1,250 per semester for local freshers and GHâ‚µ1,125 for continuing local students. Confirm 2026/27 rates and bed allocation with UG.","rooms":[("Shared","Local fresher rate",1250,"per semester (2025/26)"),("Shared","Continuing local rate",1125,"per semester (2025/26)")]},
        {"name":"Acolatse Hall","description":"Ho Technical University residence. HTU publishes this fee for the 2026/27 academic year and provides booking through its student accommodation system.","region":"Volta Region","city":"Ho","address":"Ho Technical University campus","university":"Ho Technical University","facilities":"University residence, On-campus","source_url":htu_source,"price_note":"Official HTU 2026/27 accommodation fee schedule.","rooms":[("Shared","Hall accommodation",2170,"per academic year")]},
        {"name":"Vodzi Hall","description":"Ho Technical University residence. HTU publishes this fee for the 2026/27 academic year and provides booking through its student accommodation system.","region":"Volta Region","city":"Ho","address":"Ho Technical University campus","university":"Ho Technical University","facilities":"University residence, On-campus","source_url":htu_source,"price_note":"Official HTU 2026/27 accommodation fee schedule.","rooms":[("Shared","Hall accommodation",2170,"per academic year")]},
        {"name":"GETFund Hostel","description":"Ho Technical University residence. The 2026/27 schedule lists separate large and small four-person rooms and six-person rooms.","region":"Volta Region","city":"Ho","address":"Ho Technical University campus","university":"Ho Technical University","facilities":"University residence, On-campus","source_url":htu_source,"price_note":"Official HTU 2026/27 accommodation fee schedule; male and female options are listed at the same rate.","rooms":[("Shared","4-in-1, large",2600,"per academic year"),("Shared","4-in-1, small",2300,"per academic year"),("Shared","6-in-1",2170,"per academic year")]},
        {"name":"Defiat Hostel","description":"Ho Technical University hostel. HTU lists the four-person room rate for 2026/27.","region":"Volta Region","city":"Ho","address":"Ho Technical University","university":"Ho Technical University","facilities":"Student hostel","source_url":htu_source,"price_note":"Official HTU 2026/27 accommodation fee schedule; listed rate is for four occupants.","rooms":[("Shared","4-in-1",4000,"per academic year")]},
        {"name":"Albert Acquah Hall","description":"Garden City University on-campus residence. The university publishes annual rates for one-, two-, three-, and four-person rooms.","region":"Ashanti Region","city":"Kumasi","address":"Garden City University","university":"Garden City University","facilities":"Air conditioning, Internet, Study rooms, DSTV, Wardrobes","source_url":gcu_source,"price_note":"Official Garden City University rates for the 2026/27 academic year.","rooms":[("Single","1 person",12000,"per academic year"),("Double","2 people",6000,"per academic year"),("Shared","3 people",4500,"per academic year"),("Shared","4 people",3500,"per academic year")]},
        {"name":"Lawyer Antwi Trinity Hall","description":"Garden City University on-campus residence with private facilities, internet access, security, and common rooms.","region":"Ashanti Region","city":"Kumasi","address":"Garden City University","university":"Garden City University","facilities":"Private facilities, Internet, 24/7 security, Common rooms","source_url":gcu_source,"price_note":"Official Garden City University rate for the 2026/27 academic year.","rooms":[("Double","2 people",6500,"per academic year")]},
        {"name":"Sarki Hostel","description":"Garden City University on-campus hostel with water supply, 24/7 power, and a secure student community.","region":"Ashanti Region","city":"Kumasi","address":"Garden City University","university":"Garden City University","facilities":"Water supply, 24/7 power, Secure environment","source_url":gcu_source,"price_note":"Official Garden City University rates for the 2026/27 academic year.","rooms":[("Single","1 person",8000,"per academic year"),("Double","2 people",4000,"per academic year")]},
        {"name":"Godfrey Hostel","description":"Private hostel in Kwaprow, about one kilometre from the University of Cape Coast. The provider lists per-person annual prices and facilities on its website.","region":"Central Region","city":"Cape Coast","address":"Kwaprow, about 1 km from UCC","university":"University of Cape Coast (UCC)","facilities":"Water, Electricity, Kitchenette, Parking, Standby generator, DSTV","source_url":"https://godfreyhostelucc.com/","price_note":"Rates currently published by the hostel as per-person prices per annum. Confirm the applicable academic year and room availability directly with the provider.","rooms":[("Shared","4-bed room, per person",3000,"per annum"),("Shared","3-person room, per person",3000,"per annum"),("Double","2-person twin room, per person",4500,"per annum"),("Single","1 person",5500,"per annum")]},
    ]
    listings.extend([
        {"name":"UPSA Hostel A","description":"University of Professional Studies, Accra residence. Students apply through the university hostel system; an application does not guarantee bed allocation.","region":"Greater Accra Region","city":"Accra","address":"UPSA campus, Accra","university":"University of Professional Studies, Accra (UPSA)","facilities":"University residence, Student application and allocation","source_url":"https://upsa.edu.gh/opening-of-hostel-application-portal-for-continuing-students-first-semester-2025-26-academic-year/","price_note":"Official UPSA first-semester 2025/26 notice. Totals include hall dues and a refundable GHâ‚µ200 damage deposit. Confirm current-year rates and bed allocation with UPSA.","rooms":[("Shared","4-in-1; total includes refundable deposit",2070,"per semester (2025/26)"),("Double","2-in-1; total includes refundable deposit",5700,"per semester (2025/26)")]},
        {"name":"Matthew Opoku Prempeh Hostel","image_url":"https://metrotvonline.com/wp-content/uploads/2024/11/IMG-20241119-WA0055.jpg","description":"UPSA university residence. The university's hostel notice says students apply through the hostel administration and pay only after allocation.","region":"Greater Accra Region","city":"Accra","address":"UPSA campus, Accra","university":"University of Professional Studies, Accra (UPSA)","facilities":"University residence, Student application and allocation","source_url":"https://upsa.edu.gh/opening-of-hostel-application-portal-for-continuing-students-first-semester-2025-26-academic-year/","price_note":"Official UPSA first-semester 2025/26 notice. Totals include hall dues and a refundable GHâ‚µ200 damage deposit. Confirm current-year rates and bed allocation with UPSA.","rooms":[("Shared","4-in-1; total includes refundable deposit",2510,"per semester (2025/26)"),("Double","2-in-1; total includes refundable deposit",6995,"per semester (2025/26)")]},
        {"name":"Amon Kotei Hostel","image_url":"https://www.ghanabusinessnews.com/wp-content/uploads/2023/03/UPSA-hostel.jpg","description":"UPSA university residence listed in the university's hostel fee and reservation notice.","region":"Greater Accra Region","city":"Accra","address":"UPSA campus, Accra","university":"University of Professional Studies, Accra (UPSA)","facilities":"University residence, Student application and allocation","source_url":"https://upsa.edu.gh/opening-of-hostel-application-portal-for-continuing-students-first-semester-2025-26-academic-year/","price_note":"Official UPSA first-semester 2025/26 notice. Totals include hall dues and a refundable GHâ‚µ200 damage deposit. Confirm current-year rates and bed allocation with UPSA.","rooms":[("Shared","4-in-1; total includes refundable deposit",2620,"per semester (2025/26)"),("Double","2-in-1; total includes refundable deposit",7105,"per semester (2025/26)")]}
    ])
    for listing in listings:
        existing = db.execute("SELECT id FROM hostels WHERE name=?", (listing["name"],)).fetchone()
        fields = (listing["description"],listing["region"],listing["city"],listing["address"],listing["university"],listing["facilities"],listing.get("image_url"),listing["source_url"],listing["price_note"])
        if existing:
            hostel_id=existing["id"]
            db.execute("""UPDATE hostels SET description=?,region=?,city=?,address=?,university=?,facilities=?,image_url=?,source_url=?,price_note=?,is_directory=1 WHERE id=?""",( *fields,hostel_id))
        else:
            cur=db.execute("""INSERT INTO hostels (manager_id,name,description,region,city,address,university,facilities,image_url,verified,created_at,source_url,price_note,is_directory) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?,1)""",(manager_id,listing["name"],*fields[:7],now(),*fields[7:]))
            hostel_id=cur.lastrowid
        for room_type,room_label,price,period in listing["rooms"]:
            existing_room=db.execute(
                """SELECT id FROM rooms
                   WHERE hostel_id=? AND room_type=? AND room_label=? AND price_period=?""",
                (hostel_id,room_type,room_label,period),
            ).fetchone()
            if not existing_room:
                db.execute("""INSERT INTO rooms (hostel_id,room_type,room_label,price,price_period,total_rooms,available_rooms) VALUES(?,?,?,?,?,0,0)""",(hostel_id,room_type,room_label,price,period))
    db.commit()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_int(value, default=0, minimum=0):
    if value is None:
        return default
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(parsed, minimum) if minimum is not None else parsed


def safe_float(value, default=0.0, minimum=0.0):
    if value is None:
        return default
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(parsed, minimum) if minimum is not None else parsed


def normalize_room_inventory(total, available, occupied=None):
    total = max(safe_int(total, default=0, minimum=0), 0)
    available = max(safe_int(available, default=0, minimum=0), 0)
    available = min(available, total)
    if occupied is None:
        occupied = max(total - available, 0)
    else:
        occupied = max(safe_int(occupied, default=0, minimum=0), 0)
        occupied = min(occupied, total)
        occupied = min(occupied, max(total - available, 0))
    return total, available, occupied


def required_form_value(form, key, default=""):
    value = form.get(key, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    return value


def safe_referrer(default_endpoint):
    referrer = request.referrer
    if referrer:
        parsed = urlparse(referrer)
        if parsed.scheme in {"http", "https"} and parsed.netloc == request.host:
            return referrer
    return url_for(default_endpoint)


def media_url(path):
    if str(path).startswith("http"):
        return path
    if not path:
        path = DEFAULT_COVER
    return url_for("static", filename=path)


def save_uploaded_photos(files):
    saved = []
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    for storage in files:
        if not storage or not getattr(storage, "filename", ""):
            continue
        ext = Path(storage.filename).suffix.lower()
        if ext not in ALLOWED_PHOTO_EXT:
            flash(f"Skipped {storage.filename}. Use JPG, PNG, WEBP, GIF, MP4, WEBM or MOV.", "warning")
            continue
        data = storage.read()
        if not data:
            continue
        if len(data) > MAX_PHOTO_BYTES:
            flash(f"Skipped {storage.filename}. Each media file must be 16MB or smaller.", "warning")
            continue
        filename = f"{uuid.uuid4().hex}{ext}"
        dest = UPLOAD_ROOT / filename
        dest.write_bytes(data)
        saved.append((f"uploads/{filename}", "video" if ext in {".mp4", ".webm", ".mov"} else "image"))
    return saved


def store_photos(db, owner_id, files, hostel_id=None, room_id=None):
    media = save_uploaded_photos(files)
    for path, media_type in media:
        db.execute(
            "INSERT INTO photos(owner_id,hostel_id,path,created_at,room_id,media_type) VALUES(?,?,?,?,?,?)",
            (owner_id, hostel_id, path, now(), room_id, media_type),
        )
    if media and hostel_id:
        first_image = next((path for path, kind in media if kind == "image"), None)
        if first_image:
            db.execute("UPDATE hostels SET image_url=?, updated_at=? WHERE id=?", (first_image, now(), hostel_id))
    if media and room_id:
        db.execute("UPDATE rooms SET updated_at=? WHERE id=?", (now(), room_id))
    return [path for path, _ in media]


def delete_photo_file(path):
    if not path or str(path).startswith("http"):
        return
    file_path = BASE_DIR / "static" / path
    if file_path.is_file() and UPLOAD_ROOT in file_path.resolve().parents:
        file_path.unlink(missing_ok=True)


@app.context_processor
def inject_globals():
    return {
        "regions": REGIONS,
        "universities": UNIVERSITY_NAMES,
        "universities_by_region": UNIVERSITIES_BY_REGION,
        "current_user": current_user(),
        "app_name": APP_NAME,
        "app_slogan": APP_SLOGAN,
        "media_url": media_url,
        "user_display_name": user_display_name,
        "relative_time": relative_time,
        "is_stale": is_stale,
        "whatsapp_url": whatsapp_url,
        "availability_status": availability_status,
        "csrf_token": csrf_token,
    }


def csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.before_request
def protect_state_changing_requests():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        csrf_token()
        return
    expected = session.get("_csrf_token")
    submitted = request.form.get("_csrf_token") or request.headers.get("X-CSRF-Token")
    if not expected or not submitted or not secrets.compare_digest(expected, submitted):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Your session expired. Refresh and try again."}), 400
        abort(400)


@app.after_request
def add_auth_api_cors_headers(response):
    if request.path.startswith("/api/"):
        origin = request.headers.get("Origin")
        if origin in app.config["NAIL_FRONTEND_ORIGINS"]:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-CSRF-Token"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
            response.headers.add("Vary", "Origin")
    return response


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    db.close()
    return user


def user_display_name(user):
    if not user:
        return ""
    if user["role"] == "manager":
        title = "Mrs" if str(user["gender"]).lower() in ("female", "woman", "mrs") else "Mr"
        return f"{title} {user['full_name']}"
    return user["full_name"]


def relative_time(value):
    if not value:
        return "Recently"
    try:
        elapsed = datetime.now(timezone.utc).replace(tzinfo=None) - datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return "Recently"
    minutes = max(int(elapsed.total_seconds() // 60), 0)
    if minutes < 60:
        return f"{minutes} minutes ago" if minutes != 1 else "1 minute ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} hours ago" if hours != 1 else "1 hour ago"
    days = hours // 24
    return f"{days} days ago" if days != 1 else "1 day ago"

def is_stale(value, days=30):
    if not value:
        return True
    try:
        return datetime.now(timezone.utc).replace(tzinfo=None) - datetime.fromisoformat(value) > timedelta(days=days)
    except (TypeError, ValueError):
        return True

def whatsapp_url(phone):
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if digits.startswith("0"):
        digits = "233" + digits[1:]
    return f"https://wa.me/{digits}" if digits else ""

def availability_status(available_rooms):
    available = int(available_rooms or 0)
    if available <= 0:
        return "Fully Occupied"
    if available <= 5:
        return "Limited Availability"
    return "Available"


def record_price(db, room_id, price, price_period):
    db.execute("INSERT INTO price_history(room_id,price,price_period,recorded_at) VALUES(?,?,?,?)",
               (room_id, price, price_period, now()))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            flash("Please sign in first.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please sign in first.", "warning")
                return redirect(url_for("login"))
            if user["role"] not in roles:
                abort(403)
            if user["role"] == "manager" and user["email"].lower() != PHC_EMAIL:
                abort(403)
            if user["role"] == "manager" and user["approval_status"] == "suspended":
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def get_hostel_listings(db, filters):
    region = filters.get("region", "")
    university = filters.get("university", "")
    query = filters.get("q", "")
    room_type = filters.get("room_type", "")
    min_price = filters.get("min_price", "")
    max_price = filters.get("max_price", "")
    available_only = filters.get("available_only", "")
    min_price_value = safe_float(min_price, default=None, minimum=0.0) if min_price else None
    max_price_value = safe_float(max_price, default=None, minimum=0.0) if max_price else None

    sql = """SELECT h.*, MIN(r.price) min_price, MIN(r.price_period) price_period,
                    MIN(r.room_type) room_type, SUM(r.available_rooms) available_rooms
             FROM hostels h LEFT JOIN rooms r ON r.hostel_id=h.id
             WHERE h.verified=1 AND h.approval_status='approved' AND h.university=?"""
    params = [TTU_NAME]
    if region:
        sql += " AND h.region=?"
        params.append(region)
    if university:
        sql += " AND h.university=?"
        params.append(university)
    if query:
        sql += " AND (h.name LIKE ? OR h.city LIKE ? OR h.address LIKE ? OR IFNULL(h.university,'') LIKE ?)"
        like = f"%{query}%"
        params += [like, like, like, like]
    sql += " GROUP BY h.id"
    having = []
    having_params = []
    if room_type:
        having.append("SUM(CASE WHEN r.room_type=? THEN 1 ELSE 0 END)>0")
        having_params.append(room_type)
    if max_price_value is not None:
        if room_type:
            having.append("MIN(CASE WHEN r.room_type=? THEN r.price END) <= ?")
            having_params.extend([room_type, max_price_value])
        else:
            having.append("MIN(r.price) <= ?")
            having_params.append(max_price_value)
    if min_price_value is not None:
        if room_type:
            having.append("MIN(CASE WHEN r.room_type=? THEN r.price END) >= ?")
            having_params.extend([room_type, min_price_value])
        else:
            having.append("MIN(r.price) >= ?")
            having_params.append(min_price_value)
    if available_only == "1":
        having.append("COALESCE(SUM(r.available_rooms),0) > 0")
    if university or region:
        having.append("(COALESCE(SUM(r.available_rooms),0) > 0 OR MAX(h.is_directory)=1)")
    if having:
        sql += " HAVING " + " AND ".join(having)
        params += having_params
    sql += " ORDER BY available_rooms DESC, h.created_at DESC"
    return db.execute(sql, params).fetchall()


@app.route("/")
def index():
    db = get_db()
    region = ""
    university = TTU_NAME
    q = ""
    room_type = request.args.get("room_type", "")
    min_price = request.args.get("min_price", "")
    max_price = request.args.get("max_price", "")
    available_only = request.args.get("available_only", "")
    min_price_value = safe_float(min_price, default=None, minimum=0.0) if min_price else None
    max_price_value = safe_float(max_price, default=None, minimum=0.0) if max_price else None
    hostels = get_hostel_listings(db, request.args)
    comparison_rows = []
    comparison_stats = []
    if room_type or min_price or max_price:
        comparison_sql = """SELECT h.name hostel_name, h.id hostel_id, h.city, h.region, h.area,
                                  r.room_type, r.price, r.price_period, r.available_rooms
                           FROM hostels h JOIN rooms r ON r.hostel_id=h.id
                           WHERE h.verified=1 AND h.approval_status='approved'"""
        comparison_params = []
        if region:
            comparison_sql += " AND h.region=?"; comparison_params.append(region)
        comparison_sql += " AND h.university=?"; comparison_params.append(TTU_NAME)
        if q:
            comparison_sql += " AND (h.name LIKE ? OR h.city LIKE ? OR h.address LIKE ? OR IFNULL(h.area,'') LIKE ? OR IFNULL(h.university,'') LIKE ?)"
            like = f"%{q}%"
            comparison_params.extend([like, like, like, like, like])
        if room_type:
            comparison_sql += " AND r.room_type=?"; comparison_params.append(room_type)
        if max_price_value is not None:
            comparison_sql += " AND r.price<=?"; comparison_params.append(max_price_value)
        if min_price_value is not None:
            comparison_sql += " AND r.price>=?"; comparison_params.append(min_price_value)
        if available_only == "1":
            comparison_sql += " AND r.available_rooms>0"
        comparison_sql += " ORDER BY r.price ASC, r.available_rooms DESC"
        comparison_rows = db.execute(comparison_sql, comparison_params).fetchall()
        comparison_stats = db.execute("""SELECT r.room_type, ROUND(AVG(r.price),2) average_price,
                                               MIN(r.price) lowest_price, MAX(r.price) highest_price,
                                               SUM(r.available_rooms) available_rooms
                                        FROM hostels h JOIN rooms r ON r.hostel_id=h.id
                                        WHERE h.verified=1 AND h.approval_status='approved'""" +
                                      (" AND h.region=?" if region else "") +
                                      (" AND h.university=?" if university else "") +
                                      " GROUP BY r.room_type ORDER BY average_price",
                                      ([region] if region else []) + ([university] if university else [])).fetchall()
    recent_hostels = db.execute("""SELECT h.*, MIN(r.price) min_price, MIN(r.price_period) price_period,
                                         MIN(r.room_type) room_type, SUM(r.available_rooms) available_rooms
                                  FROM hostels h LEFT JOIN rooms r ON r.hostel_id=h.id
                                  WHERE h.verified=1 AND h.approval_status='approved'
                                  GROUP BY h.id ORDER BY COALESCE(h.updated_at,h.created_at) DESC LIMIT 4""").fetchall()
    db.close()
    selected_uni = UNIVERSITY_LOOKUP.get(TTU_NAME)
    prices = [float(hostel["min_price"]) for hostel in hostels if hostel["min_price"] is not None]
    price_comparison = None
    if prices:
        price_comparison = {
            "area": "Takoradi Technical University",
            "count": len(prices),
            "lowest": min(prices),
            "highest": max(prices),
            "average": sum(prices) / len(prices),
        }
    return render_template(
        "index.html",
        hostels=hostels,
        q=q,
        selected_region=region,
        selected_university="",
        selected_uni=selected_uni,
        room_type=room_type,
        max_price=max_price,
        min_price=min_price,
        available_only=available_only,
        price_comparison=price_comparison,
        comparison_rows=comparison_rows,
        comparison_stats=comparison_stats,
        recent_hostels=recent_hostels,
    )


@app.route("/api/universities")
def api_universities():
    region = request.args.get("region", "")
    if region:
        names = UNIVERSITIES_BY_REGION.get(region, [])
    else:
        names = UNIVERSITY_NAMES
    return jsonify({"universities": names})


def public_room_payload(room):
    return {
        "id": room["id"],
        "hostel_id": room["hostel_id"],
        "room_type": room["room_type"],
        "price": room["price"],
        "room_label": room["room_label"],
        "price_period": room["price_period"],
        "description": room["description"],
        "total_rooms": room["total_rooms"],
        "available_rooms": room["available_rooms"],
        "occupied_rooms": room["occupied_rooms"],
        "availability": availability_status(room["available_rooms"]),
    }


def load_hostel_detail(db, hostel_id):
    hostel = db.execute(
        """SELECT h.*, u.full_name manager_name
           FROM hostels h JOIN users u ON u.id=h.manager_id
           WHERE h.id=? AND h.verified=1 AND h.approval_status='approved'""",
        (hostel_id,),
    ).fetchone()
    if not hostel:
        return None, [], []
    rooms = db.execute(
        "SELECT * FROM rooms WHERE hostel_id=? ORDER BY price",
        (hostel_id,),
    ).fetchall()
    photos = db.execute(
        "SELECT * FROM photos WHERE hostel_id=? ORDER BY created_at DESC",
        (hostel_id,),
    ).fetchall()
    return hostel, rooms, photos


def get_booking_room(db, room_id):
    return db.execute(
        """SELECT r.*, h.id hostel_id, h.name hostel_name, h.manager_id,
                  h.contact_phone, h.contact_email
           FROM rooms r JOIN hostels h ON h.id=r.hostel_id
           WHERE r.id=?""",
        (room_id,),
    ).fetchone()


def room_has_availability(room, rooms_requested=1):
    return bool(room and room["available_rooms"] >= rooms_requested and rooms_requested > 0)


def validate_booking_request(room, data):
    string_fields = ("full_name", "phone", "email", "move_in_date", "payment_period")
    if any(not isinstance(data.get(field), str) for field in string_fields):
        return None, "Enter valid booking details and choose a future move-in date."
    if data.get("message") is not None and not isinstance(data.get("message"), str):
        return None, "Enter valid booking details and choose a future move-in date."

    full_name = data.get("full_name", "").strip()
    phone = data.get("phone", "").strip()
    email = data.get("email", "").strip()
    message = (data.get("message") or "").strip()
    move_in_date = data.get("move_in_date", "").strip()
    payment_period = data.get("payment_period", "").strip()
    rooms_requested = safe_int(data.get("rooms_requested", 1), default=None, minimum=None)

    try:
        parsed_move_in_date = date.fromisoformat(move_in_date)
    except ValueError:
        parsed_move_in_date = None

    if (
        not full_name
        or not phone
        or not email
        or parsed_move_in_date is None
        or parsed_move_in_date.isoformat() != move_in_date
        or parsed_move_in_date < datetime.now(timezone.utc).date()
        or payment_period not in {"month", "semester", "year"}
        or rooms_requested is None
        or rooms_requested < 1
    ):
        return None, "Enter valid booking details and choose a future move-in date."
    if not room_has_availability(room, rooms_requested):
        return None, "The requested number of rooms is no longer available."

    return {
        "full_name": full_name,
        "phone": phone,
        "email": email,
        "rooms_requested": rooms_requested,
        "move_in_date": move_in_date,
        "payment_period": payment_period,
        "message": message,
    }, None


def create_booking(db, room, booking_data, student_id):
    reference = generate_booking_reference(db, room["hostel_name"])
    while db.execute(
        "SELECT 1 FROM bookings WHERE booking_reference=?",
        (reference,),
    ).fetchone():
        reference = generate_booking_reference(db, room["hostel_name"])

    amount = float(room["price"]) * booking_data["rooms_requested"]
    cursor = db.execute(
        """INSERT INTO bookings(
            room_id, hostel_id, student_id, booking_reference, student_name, student_phone,
            student_email, rooms_requested, move_in_date, payment_period, message,
            amount, status, payment_reference, created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            room["id"],
            room["hostel_id"],
            student_id,
            reference,
            booking_data["full_name"],
            booking_data["phone"],
            booking_data["email"],
            booking_data["rooms_requested"],
            booking_data["move_in_date"],
            booking_data["payment_period"],
            booking_data["message"],
            amount,
            "pending",
            reference,
            now(),
            now(),
        ),
    )
    return {
        "id": cursor.lastrowid,
        "booking_reference": reference,
        "status": "pending",
        "amount": amount,
        "room_id": room["id"],
        "hostel_id": room["hostel_id"],
        "student_id": student_id,
        **booking_data,
    }


@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        abort(403)
    return render_template("register.html")


@app.route("/student/signup", methods=["GET", "POST"])
def student_signup():
    if request.method == "POST":
        user, error, status = register_student_account(request.form)
        if error:
            flash(error, "danger")
            return render_template("student_signup.html", form_data=request.form), status
        session["user_id"] = user["id"]
        flash("Student account created. You can now explore hostel details.", "success")
        return redirect(url_for("index"))
    return render_template("student_signup.html")


def register_student_account(data):
    string_fields = ("full_name", "email", "password", "phone", "gender")
    if any(not isinstance(data.get(field), str) for field in string_fields):
        return None, "Please complete all required student sign-up fields.", 400
    institution_value = TTU_NAME
    name = data.get("full_name", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    phone = data.get("phone", "").strip()
    institution = institution_value.strip()
    gender = data.get("gender", "").strip()

    if not all((name, email, password, phone, gender)):
        return None, "Please complete all required student sign-up fields.", 400
    if not isinstance(password, str) or len(password) < 8:
        return None, "Your password must be at least 8 characters long.", 400
    if gender not in ("male", "female"):
        return None, "Choose a valid gender.", 400

    db = get_db()
    try:
        cursor = db.execute(
            """INSERT INTO users
               (full_name,email,password_hash,role,institution,phone,gender,created_at,approval_status)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                name,
                email,
                generate_password_hash(password),
                "student",
                institution,
                phone,
                gender,
                now(),
                "approved",
            ),
        )
        db.commit()
        user = db.execute(
            "SELECT id, full_name, email, role, phone, institution, gender FROM users WHERE id=?",
            (cursor.lastrowid,),
        ).fetchone()
        return user, None, 201
    except sqlite3.IntegrityError:
        return None, "That email is already registered.", 409
    finally:
        db.close()


@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        email = required_form_value(request.form, "email").lower()
        password = required_form_value(request.form, "password")
        if not email or not password:
            flash("Please enter both email and password.", "danger")
            return render_template("login.html")
        user = authenticate_user(email, password)
        if user:
            session.clear()
            session["user_id"] = user["id"]
            flash("Welcome back.", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "danger")
    return render_template("login.html")


def authenticate_user(email, password):
    db = get_db()
    try:
        user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    finally:
        db.close()
    if user and check_password_hash(user["password_hash"], password):
        return user
    return None


@app.get("/api/auth/csrf")
def api_auth_csrf():
    return jsonify({"csrf_token": csrf_token()})


def safe_user_payload(user):
    return {
        "id": user["id"],
        "full_name": user["full_name"],
        "email": user["email"],
        "role": user["role"],
        "phone": user["phone"],
        "institution": user["institution"],
        "gender": user["gender"],
    }


@app.get("/api/auth/me")
def api_auth_me():
    user = current_user()
    if not user:
        return jsonify({"error": "Authentication required."}), 401
    return jsonify({"user": safe_user_payload(user)})


@app.post("/api/auth/login")
def api_auth_login():
    if not request.is_json:
        return jsonify({"error": "Send credentials as JSON."}), 400

    credentials = request.get_json(silent=True)
    if not isinstance(credentials, dict):
        return jsonify({"error": "Send valid JSON credentials."}), 400

    email = credentials.get("email")
    password = credentials.get("password")
    if not isinstance(email, str) or not email.strip() or not isinstance(password, str) or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = authenticate_user(email.strip().lower(), password)
    if not user:
        return jsonify({"error": "Invalid email or password."}), 401

    session.clear()
    session["user_id"] = user["id"]
    return jsonify({"user": safe_user_payload(user)})


@app.post("/api/auth/student/register")
def api_student_register():
    if not request.is_json:
        return jsonify({"error": "Send registration details as JSON."}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send valid JSON registration details."}), 400

    user, error, status = register_student_account(data)
    if error:
        return jsonify({"error": error}), status

    session.clear()
    session["user_id"] = user["id"]
    return jsonify({"user": safe_user_payload(user)}), status


@app.post("/api/auth/logout")
def api_auth_logout():
    session.clear()
    return jsonify({"message": "Signed out."})


def api_student_user():
    user = current_user()
    if not user:
        return None, (jsonify({"error": "Authentication required."}), 401)
    if user["role"] != "student":
        return None, (jsonify({"error": "A student account is required."}), 403)
    return user, None


@app.get("/api/hostels")
def api_hostels():
    db = get_db()
    try:
        hostels = get_hostel_listings(db, request.args)
        if not hostels:
            return jsonify({"hostels": []})
        ids = [hostel["id"] for hostel in hostels]
        placeholders = ",".join("?" for _ in ids)
        room_rows = db.execute(
            f"SELECT * FROM rooms WHERE hostel_id IN ({placeholders}) ORDER BY price",
            ids,
        ).fetchall()
        rooms_by_hostel = {}
        for room in room_rows:
            rooms_by_hostel.setdefault(room["hostel_id"], []).append(public_room_payload(room))

        return jsonify({
            "hostels": [
                {
                    "id": hostel["id"],
                    "name": hostel["name"],
                    "description": hostel["description"],
                    "region": hostel["region"],
                    "city": hostel["city"],
                    "address": hostel["address"],
                    "area": hostel["area"],
                    "university": hostel["university"],
                    "facilities": hostel["facilities"],
                    "rules": hostel["rules"],
                    "contact_phone": hostel["contact_phone"],
                    "contact_email": hostel["contact_email"],
                    "image_url": media_url(hostel["image_url"]),
                    "available_rooms": hostel["available_rooms"] or 0,
                    "min_price": hostel["min_price"],
                    "price_period": hostel["price_period"],
                    "rooms": rooms_by_hostel.get(hostel["id"], []),
                }
                for hostel in hostels
            ]
        })
    finally:
        db.close()


@app.get("/api/hostels/<int:hostel_id>")
def api_hostel_detail(hostel_id):
    if not current_user():
        return jsonify({"error": "Sign in to view hostel details."}), 401
    db = get_db()
    try:
        hostel, rooms, photos = load_hostel_detail(db, hostel_id)
        if not hostel:
            return jsonify({"error": "Hostel not found."}), 404
        db.execute(
            "UPDATE hostels SET view_count=view_count+1, last_viewed_at=? WHERE id=?",
            (now(), hostel_id),
        )
        db.commit()
        return jsonify({
            "hostel": {
                "id": hostel["id"],
                "name": hostel["name"],
                "description": hostel["description"],
                "region": hostel["region"],
                "city": hostel["city"],
                "area": hostel["area"],
                "address": hostel["address"],
                "university": hostel["university"],
                "facilities": hostel["facilities"],
                "rules": hostel["rules"],
                "contact_phone": hostel["contact_phone"],
                "contact_email": hostel["contact_email"],
                "image_url": media_url(hostel["image_url"]),
                "rooms": [public_room_payload(room) for room in rooms],
                "photos": [
                    {"id": photo["id"], "url": media_url(photo["path"])}
                    for photo in photos
                ],
            }
        })
    finally:
        db.close()


@app.get("/api/rooms/<int:room_id>/availability")
def api_room_availability(room_id):
    db = get_db()
    try:
        room = db.execute(
            """SELECT r.* FROM rooms r JOIN hostels h ON h.id=r.hostel_id
               WHERE r.id=? AND h.verified=1 AND h.approval_status='approved'""",
            (room_id,),
        ).fetchone()
        if not room:
            return jsonify({"error": "Room not found."}), 404
        return jsonify({"room": public_room_payload(room)})
    finally:
        db.close()


@app.post("/api/bookings")
def api_create_booking():
    user, error_response = api_student_user()
    if error_response:
        return error_response
    if not request.is_json:
        return jsonify({"error": "Send booking details as JSON."}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send valid JSON booking details."}), 400
    room_id = safe_int(data.get("room_id"), default=None, minimum=None)
    if room_id is None or room_id < 1:
        return jsonify({"error": "A valid room_id is required."}), 400

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        room = get_booking_room(db, room_id)
        if not room:
            return jsonify({"error": "Room not found."}), 404
        booking_data, validation_error = validate_booking_request(room, data)
        if validation_error:
            status = 409 if "no longer available" in validation_error else 400
            return jsonify({"error": validation_error}), status

        booking = create_booking(db, room, booking_data, user["id"])
        db.commit()
        return jsonify({
            "booking": {
                "id": booking["id"],
                "booking_reference": booking["booking_reference"],
                "status": booking["status"],
                "amount": booking["amount"],
                "room_id": booking["room_id"],
                "hostel_id": booking["hostel_id"],
                "full_name": booking["full_name"],
                "move_in_date": booking["move_in_date"],
                "payment_period": booking["payment_period"],
                "rooms_requested": booking["rooms_requested"],
            }
        }), 201
    finally:
        db.close()


@app.get("/api/bookings")
def api_student_bookings():
    user, error_response = api_student_user()
    if error_response:
        return error_response
    db = get_db()
    try:
        bookings = db.execute(
            """SELECT b.id, b.booking_reference, b.room_id, b.hostel_id,
                      b.student_name, b.student_phone, b.student_email,
                      b.rooms_requested, b.move_in_date, b.payment_period,
                      b.message, b.amount, b.status, b.created_at, b.updated_at,
                      r.room_type, r.price, h.name AS hostel_name
               FROM bookings b
               JOIN rooms r ON r.id=b.room_id
               JOIN hostels h ON h.id=r.hostel_id
               WHERE b.student_id=?
               ORDER BY b.created_at DESC""",
            (user["id"],),
        ).fetchall()
        return jsonify({"bookings": [dict(booking) for booking in bookings]})
    finally:
        db.close()


@app.post("/api/bookings/<booking_reference>/cancel")
def api_cancel_booking(booking_reference):
    user, error_response = api_student_user()
    if error_response:
        return error_response
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        booking = db.execute(
            """SELECT id, room_id, rooms_requested, status
               FROM bookings
               WHERE booking_reference=? AND student_id=?""",
            (booking_reference, user["id"]),
        ).fetchone()
        if not booking:
            return jsonify({"error": "Booking not found."}), 404
        if booking["status"] not in {"pending", "approved"}:
            return jsonify({"error": "This booking can no longer be cancelled."}), 409

        if booking["status"] == "approved":
            db.execute(
                """UPDATE rooms
                   SET available_rooms=MIN(total_rooms, available_rooms+?),
                       occupied_rooms=MAX(0, occupied_rooms-?),
                       updated_at=?
                   WHERE id=?""",
                (
                    booking["rooms_requested"],
                    booking["rooms_requested"],
                    now(),
                    booking["room_id"],
                ),
            )
        db.execute(
            "UPDATE bookings SET status='cancelled', updated_at=? WHERE id=?",
            (now(), booking["id"]),
        )
        db.commit()
        return jsonify({"booking_reference": booking_reference, "status": "cancelled"})
    finally:
        db.close()


@app.get("/api/profile")
def api_get_profile():
    user, error_response = api_student_user()
    if error_response:
        return error_response
    return jsonify({"profile": safe_user_payload(user)})


@app.patch("/api/profile")
def api_update_profile():
    user, error_response = api_student_user()
    if error_response:
        return error_response
    if not request.is_json:
        return jsonify({"error": "Send profile fields as JSON."}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send valid JSON profile fields."}), 400

    editable_fields = {"full_name", "phone", "institution", "gender"}
    if not data or data.keys() - editable_fields:
        return jsonify({"error": "Only full_name, phone, institution, and gender may be updated."}), 400
    updates = {}
    for key in ("full_name", "phone", "institution", "gender"):
        if key in data:
            if not isinstance(data[key], str):
                return jsonify({"error": f"{key} must be text."}), 400
            updates[key] = data[key].strip()
    if "full_name" in updates and not updates["full_name"]:
        return jsonify({"error": "Full name cannot be empty."}), 400
    if "gender" in updates and updates["gender"] not in {"male", "female"}:
        return jsonify({"error": "Choose a valid gender."}), 400

    db = get_db()
    try:
        assignments = ", ".join(f"{field}=?" for field in updates)
        db.execute(
            f"UPDATE users SET {assignments} WHERE id=? AND role='student'",
            [*updates.values(), user["id"]],
        )
        db.commit()
        updated_user = db.execute(
            "SELECT id, full_name, email, role, phone, institution, gender FROM users WHERE id=?",
            (user["id"],),
        ).fetchone()
        return jsonify({"profile": safe_user_payload(updated_user)})
    finally:
        db.close()


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("index"))


@app.route("/hostel/<int:hostel_id>")
def hostel_detail(hostel_id):
    if not current_user():
        flash("Create a student account or sign in to view hostel details.", "warning")
        return redirect(url_for("student_signup"))
    db = get_db()
    hostel, rooms, photos = load_hostel_detail(db, hostel_id)
    if not hostel:
        db.close(); abort(404)
    db.execute("UPDATE hostels SET view_count=view_count+1, last_viewed_at=? WHERE id=?", (now(), hostel_id))
    db.commit()
    db.close()
    room_photos = {}
    for photo in photos:
        if photo["room_id"]:
            room_photos.setdefault(photo["room_id"], []).append(photo)
    return render_template("hostel_detail.html", hostel=hostel, rooms=rooms, photos=photos, room_photos=room_photos)


@app.route("/hostel/<int:hostel_id>/track/<event>", methods=["POST"])
def track_hostel_event(hostel_id, event):
    columns = {"call": "call_clicks", "whatsapp": "whatsapp_clicks"}
    column = columns.get(event)
    if not column:
        abort(404)
    db = get_db()
    db.execute(f"UPDATE hostels SET {column}={column}+1 WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    return ("", 204)


@app.route("/favorite/<int:hostel_id>", methods=["POST"])
@login_required
@role_required("student")
def favorite(hostel_id):
    db = get_db()
    exists = db.execute("SELECT 1 FROM favorites WHERE student_id=? AND hostel_id=?",
                        (session["user_id"],hostel_id)).fetchone()
    if exists:
        db.execute("DELETE FROM favorites WHERE student_id=? AND hostel_id=?",
                   (session["user_id"],hostel_id))
    else:
        db.execute("INSERT OR IGNORE INTO favorites(student_id,hostel_id) VALUES(?,?)",
                   (session["user_id"],hostel_id))
    db.commit(); db.close()
    return redirect(safe_referrer("index"))


@app.route("/book/<int:room_id>", methods=["GET", "POST"])
def book(room_id):
    db = get_db()
    room = get_booking_room(db, room_id)
    if not room:
        db.close(); abort(404)
    if not room_has_availability(room):
        db.close()
        flash("That room type is currently unavailable.", "danger")
        return redirect(url_for("hostel_detail", hostel_id=room["hostel_id"]))
    if request.method == "POST":
        booking_data, error = validate_booking_request(room, request.form)
        if error:
            db.close()
            flash(error, "danger")
            return render_template(
                "booking_form.html",
                room=room,
                hostel={"id": room["hostel_id"], "name": room["hostel_name"]},
                form_data=request.form,
            ), 400
        user = current_user()
        student_id = user["id"] if user and user["role"] == "student" else ensure_guest_student(db)
        booking = create_booking(db, room, booking_data, student_id)
        db.commit(); db.close()
        return redirect(url_for("booking_confirmation", booking_reference=booking["booking_reference"]))
    db.close()
    return render_template("booking_form.html", room=room, hostel={"id": room["hostel_id"], "name": room["hostel_name"]}, form_data=None)


@app.route("/booking/confirmation/<booking_reference>")
def booking_confirmation(booking_reference):
    db = get_db()
    booking = db.execute("""SELECT b.*, r.room_type, h.name hostel_name, h.id hostel_id
                           FROM bookings b JOIN rooms r ON r.id=b.room_id
                           JOIN hostels h ON h.id=b.hostel_id
                           WHERE b.booking_reference=?""", (booking_reference,)).fetchone()
    db.close()
    if not booking:
        abort(404)
    return render_template("booking_confirmation.html", booking=booking)


@app.route("/report/<int:hostel_id>", methods=["POST"])
def report(hostel_id):
    reason = request.form.get("reason","").strip()
    if reason:
        db = get_db()
        user = current_user()
        if not user or user["role"] != "student":
            db.close()
            flash("Please sign in as a TTU student to send a report to the PHC team.", "warning")
            return redirect(url_for("login"))
        hostel = db.execute("SELECT id FROM hostels WHERE id=?", (hostel_id,)).fetchone()
        if not hostel:
            db.close(); abort(404)
        db.execute("""INSERT INTO complaints(student_id,hostel_id,student_name,student_email,student_phone,subject,message,created_at)
                  VALUES(?,?,?,?,?,?,?,?)""", (user["id"], hostel_id, user["full_name"], user["email"], user["phone"] or "", "Listing report", reason, now()))
        db.commit(); db.close()
        flash("Your report has been sent to the Private Hostel Coordinator.", "success")
    return redirect(url_for("hostel_detail", hostel_id=hostel_id))


@app.route("/complaints/new", methods=["POST"])
@login_required
@role_required("student")
def submit_complaint():
    user = current_user()
    subject = request.form.get("subject", "").strip()
    message = request.form.get("message", "").strip()
    hostel_id = safe_int(request.form.get("hostel_id"), default=None, minimum=1) if request.form.get("hostel_id") else None
    if not subject or not message:
        flash("Add a subject and a few details so the PHC team can help.", "danger")
        return redirect(safe_referrer("index"))
    db = get_db()
    if hostel_id and not db.execute("SELECT 1 FROM hostels WHERE id=?", (hostel_id,)).fetchone():
        db.close(); abort(404)
    db.execute("""INSERT INTO complaints(student_id,hostel_id,student_name,student_email,student_phone,subject,message,created_at)
                  VALUES(?,?,?,?,?,?,?,?)""", (user["id"], hostel_id, user["full_name"], user["email"], user["phone"] or "", subject, message, now()))
    db.commit(); db.close()
    flash("Your complaint has been sent to the Private Hostel Coordinator. We will follow up with you.", "success")
    return redirect(safe_referrer("dashboard"))


@app.route("/manager/complaint/<int:complaint_id>/acknowledge", methods=["POST"])
@login_required
@role_required("manager")
def acknowledge_complaint(complaint_id):
    db = get_db()
    cur = db.execute("UPDATE complaints SET status='acknowledged', acknowledged_at=? WHERE id=? AND status='open'", (now(), complaint_id))
    db.commit(); db.close()
    flash("Acknowledgement sent. The PHC team will contact the student shortly.", "success" if cur.rowcount else "info")
    return redirect(url_for("manager_dashboard"))


@app.route("/dashboard")
@login_required
def dashboard():
    user = current_user()
    if user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))
    if user["role"] == "manager":
        return redirect(url_for("manager_dashboard"))
    db = get_db()
    bookings = db.execute("""SELECT b.*, r.room_type, r.price, h.name hostel_name
                             FROM bookings b JOIN rooms r ON r.id=b.room_id
                             JOIN hostels h ON h.id=r.hostel_id
                             WHERE b.student_id=? ORDER BY b.created_at DESC""",
                          (user["id"],)).fetchall()
    favorites = db.execute("""SELECT h.* FROM favorites f JOIN hostels h ON h.id=f.hostel_id
                              WHERE f.student_id=?""", (user["id"],)).fetchall()
    complaints = db.execute("""SELECT c.*, h.name hostel_name FROM complaints c
                               LEFT JOIN hostels h ON h.id=c.hostel_id
                               WHERE c.student_id=? ORDER BY c.created_at DESC""", (user["id"],)).fetchall()
    photos = db.execute("""SELECT * FROM photos WHERE owner_id=? AND hostel_id IS NULL
                           ORDER BY created_at DESC""", (user["id"],)).fetchall()
    db.close()
    return render_template("student_dashboard.html", bookings=bookings, favorites=favorites, photos=photos, complaints=complaints)


@app.route("/phc")
@app.route("/manager")
@login_required
@role_required("manager")
def manager_dashboard():
    db = get_db()
    hostels = db.execute("SELECT * FROM hostels WHERE manager_id=? ORDER BY created_at DESC",
                         (session["user_id"],)).fetchall()
    stats = db.execute("""SELECT COUNT(*) listings,
                                 COALESCE(SUM(r.total_rooms),0) total_rooms,
                                 COALESCE(SUM(r.available_rooms),0) available_rooms,
                                 COALESCE(SUM(r.occupied_rooms),0) occupied_rooms,
                                 COALESCE(SUM(h.view_count),0) views,
                                 COALESCE(SUM(h.call_clicks),0) calls,
                                 COALESCE(SUM(h.whatsapp_clicks),0) whatsapp
                          FROM hostels h
                          LEFT JOIN (
                              SELECT hostel_id, SUM(total_rooms) total_rooms,
                                     SUM(available_rooms) available_rooms,
                                     SUM(occupied_rooms) occupied_rooms
                              FROM rooms GROUP BY hostel_id
                          ) r ON r.hostel_id=h.id
                          WHERE h.manager_id=?""", (session["user_id"],)).fetchone()
    complaints = db.execute("""SELECT c.*, h.name hostel_name FROM complaints c
                                LEFT JOIN hostels h ON h.id=c.hostel_id
                                ORDER BY CASE c.status WHEN 'open' THEN 0 ELSE 1 END, c.created_at DESC""").fetchall()
    booking_requests = db.execute("""SELECT b.*,
                                          COALESCE(NULLIF(TRIM(b.student_name), ''),
                                                   NULLIF(TRIM(student.full_name), ''),
                                                   'Guest Student') AS display_student_name,
                                          COALESCE(NULLIF(TRIM(b.student_phone), ''),
                                                   student.phone, '') AS display_student_phone,
                                          COALESCE(NULLIF(TRIM(b.student_email), ''),
                                                   student.email, '') AS display_student_email,
                                          r.room_type, h.name hostel_name
                                       FROM bookings b
                                       JOIN rooms r ON r.id=b.room_id
                                       JOIN hostels h ON h.id=r.hostel_id
                                       LEFT JOIN users student ON student.id=b.student_id
                                       WHERE h.manager_id=?
                                       ORDER BY b.created_at DESC""",
                                 (session["user_id"],)).fetchall()
    photos = db.execute("""SELECT * FROM photos WHERE owner_id=? AND hostel_id IS NULL
                           ORDER BY created_at DESC""", (session["user_id"],)).fetchall()
    hostel_photos = db.execute("""SELECT p.* FROM photos p JOIN hostels h ON h.id=p.hostel_id
                                  WHERE h.manager_id=? ORDER BY p.created_at DESC""",
                               (session["user_id"],)).fetchall()
    rooms = db.execute("""SELECT r.* FROM rooms r JOIN hostels h ON h.id=r.hostel_id
                          WHERE h.manager_id=? ORDER BY r.hostel_id, r.price""",
                       (session["user_id"],)).fetchall()
    photos_by_hostel = {}
    for photo in hostel_photos:
        photos_by_hostel.setdefault(photo["hostel_id"], []).append(photo)
    room_photos = db.execute("""SELECT p.* FROM photos p JOIN rooms r ON r.id=p.room_id
                                JOIN hostels h ON h.id=r.hostel_id
                                WHERE h.manager_id=? ORDER BY p.created_at DESC""",
                            (session["user_id"],)).fetchall()
    photos_by_room = {}
    for photo in room_photos:
        photos_by_room.setdefault(photo["room_id"], []).append(photo)
    db.close()
    return render_template("manager_dashboard.html", hostels=hostels, stats=stats,
                           booking_requests=booking_requests, complaints=complaints,
                           photos=photos, rooms=rooms, photos_by_hostel=photos_by_hostel,
                           photos_by_room=photos_by_room)


@app.route("/manager/booking/<int:booking_id>/<action>", methods=["POST"])
@login_required
@role_required("manager")
def update_booking_status(booking_id, action):
    status_by_action = {"accept": "approved", "reject": "rejected"}
    new_status = status_by_action.get(action)
    if not new_status:
        abort(404)

    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    booking = db.execute(
        """SELECT b.id, b.room_id, b.rooms_requested, b.status
           FROM bookings b
           JOIN rooms r ON r.id=b.room_id
           JOIN hostels h ON h.id=r.hostel_id
           WHERE b.id=? AND h.manager_id=?""",
        (booking_id, session["user_id"]),
    ).fetchone()
    if not booking:
        db.close()
        abort(404)
    if booking["status"] != "pending":
        db.rollback()
        db.close()
        flash("This booking request has already been handled.", "warning")
        return redirect(url_for("manager_dashboard"))

    if new_status == "approved":
        inventory_update = db.execute(
            """UPDATE rooms
               SET available_rooms=available_rooms-?,
                   occupied_rooms=occupied_rooms+?,
                   updated_at=?
               WHERE id=? AND available_rooms>=?""",
            (
                booking["rooms_requested"],
                booking["rooms_requested"],
                now(),
                booking["room_id"],
                booking["rooms_requested"],
            ),
        )
        if inventory_update.rowcount != 1:
            db.rollback()
            db.close()
            flash("There are not enough available rooms to accept this request.", "danger")
            return redirect(url_for("manager_dashboard"))

    db.execute(
        "UPDATE bookings SET status=?, updated_at=? WHERE id=? AND status='pending'",
        (new_status, now(), booking_id),
    )
    db.commit()
    db.close()
    flash(
        "Booking request accepted." if new_status == "approved" else "Booking request rejected.",
        "success",
    )
    return redirect(url_for("manager_dashboard"))


@app.route("/manager/rooms")
@login_required
@role_required("manager")
def manager_rooms():
    db = get_db()
    rooms = db.execute("""SELECT r.*, h.name hostel_name FROM rooms r JOIN hostels h ON h.id=r.hostel_id
                          WHERE h.manager_id=? ORDER BY h.name, r.price""", (session["user_id"],)).fetchall()
    db.close()
    return render_template("manager_rooms.html", rooms=rooms)


@app.route("/manager/hostel/<int:hostel_id>/delete", methods=["POST"])
@login_required
@role_required("manager")
def delete_hostel(hostel_id):
    db = get_db()
    hostel = db.execute("SELECT id FROM hostels WHERE id=? AND manager_id=?", (hostel_id, session["user_id"])).fetchone()
    if not hostel:
        db.close(); abort(403)
    booking = db.execute(
        """SELECT 1 FROM bookings b JOIN rooms r ON r.id=b.room_id
           WHERE r.hostel_id=? LIMIT 1""",
        (hostel_id,),
    ).fetchone()
    if booking:
        db.execute("UPDATE hostels SET verified=0, approval_status='removed', updated_at=? WHERE id=?", (now(), hostel_id))
        db.commit(); db.close()
        flash("The listing has been removed from student search. Booking history was retained.", "success")
        return redirect(url_for("manager_dashboard"))
    photos = db.execute("SELECT path FROM photos WHERE hostel_id=?", (hostel_id,)).fetchall()
    for photo in photos:
        delete_photo_file(photo["path"])
    db.execute("DELETE FROM hostels WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Hostel listing removed.", "success")
    return redirect(url_for("manager_dashboard"))


@app.route("/manager/profile", methods=["GET", "POST"])
@login_required
@role_required("manager")
def manager_profile():
    db = get_db()
    if request.method == "POST":
        gender = request.form.get("gender", "male")
        if gender not in ("male", "female"):
            gender = "male"
        db.execute("""UPDATE users SET full_name=?,gender=?,phone=?,institution=? WHERE id=?""",
                   (request.form["full_name"].strip(), gender, request.form.get("phone", "").strip(),
                    request.form.get("institution", "").strip(), session["user_id"]))
        db.commit(); db.close()
        flash("Profile updated.", "success")
        return redirect(url_for("manager_profile"))
    user = db.execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
    db.close()
    return render_template("profile.html", user=user)


@app.route("/manager/hostel/new", methods=["GET","POST"])
@login_required
@role_required("manager")
def new_hostel():
    if request.method == "POST":
        university = TTU_NAME
        region = "Western Region"
        name = required_form_value(request.form, "name")
        city = required_form_value(request.form, "city")
        if not name:
            flash("Please provide the hostel name.", "danger")
            return render_template("hostel_form.html", hostel=None, form_data=request.form), 400
        if not city:
            city = "Takoradi"
        room_type = required_form_value(request.form, "room_type") or "Single"
        total_rooms = safe_int(request.form.get("total_rooms"), default=None, minimum=None)
        available_rooms = safe_int(request.form.get("available_rooms"), default=None, minimum=None)
        room_price = safe_float(request.form.get("price"), default=None, minimum=None)
        room_period = required_form_value(request.form, "price_period", "month")
        if (
            total_rooms is None
            or available_rooms is None
            or room_price is None
            or total_rooms < 0
            or available_rooms < 0
            or available_rooms > total_rooms
            or room_price < 0
            or room_period not in {"month", "semester", "year"}
        ):
            flash("Enter a valid non-negative room price and inventory.", "danger")
            return render_template("hostel_form.html", hostel=None, form_data=request.form), 400
        db = get_db()
        cur = db.execute("""INSERT INTO hostels
            (manager_id,name,description,region,city,area,address,university,facilities,rules,contact_phone,contact_email,image_url,verified,created_at,updated_at,approval_status)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (session["user_id"], name, request.form.get("description", ""),
             region, city, request.form.get("area", ""), request.form.get("address", ""), university,
             request.form.get("facilities", ""), request.form.get("rules", ""), request.form.get("contact_phone", ""),
             request.form.get("contact_email", ""), None, 1, now(), now(), "approved"))
        hid = cur.lastrowid
        store_photos(db, session["user_id"], request.files.getlist("photos"), hostel_id=hid)
        total_rooms, available_rooms, occupied_rooms = normalize_room_inventory(total_rooms, available_rooms)
        room_cur = db.execute("""INSERT INTO rooms(hostel_id,room_type,price,price_period,description,total_rooms,available_rooms,occupied_rooms,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                      (hid, room_type, room_price, room_period,
                       request.form.get("room_description", ""), total_rooms, available_rooms, occupied_rooms, now()))
        record_price(db, room_cur.lastrowid, room_price, room_period)
        db.commit(); db.close()
        if current_user()["role"] == "admin":
            flash("Listing added and published.", "success")
            return redirect(url_for("admin_dashboard"))
        flash("Hostel published successfully.", "success")
        return redirect(url_for("manager_dashboard"))
    return render_template("hostel_form.html", hostel=None)


@app.route("/manager/hostel/<int:hostel_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("manager")
def edit_hostel(hostel_id):
    db = get_db()
    hostel = db.execute("SELECT * FROM hostels WHERE id=?", (hostel_id,)).fetchone()
    user = current_user()
    if not hostel:
        db.close(); abort(404)
    if user["role"] != "admin" and hostel["manager_id"] != user["id"]:
        db.close(); abort(403)
    if request.method == "POST":
        university = TTU_NAME
        region = "Western Region"
        name = required_form_value(request.form, "name")
        city = required_form_value(request.form, "city")
        if not name:
            flash("Please provide the hostel name.", "danger")
            db.close()
            return render_template("hostel_form.html", hostel=hostel, form_data=request.form), 400
        if not city:
            city = hostel["city"] if hostel else "Takoradi"
        db.execute("""UPDATE hostels SET name=?,description=?,region=?,city=?,area=?,address=?,university=?,facilities=?,rules=?,contact_phone=?,contact_email=?,updated_at=?
                  WHERE id=?""", (name, request.form.get("description", ""), region,
                  city, request.form.get("area", ""), request.form.get("address", ""), university,
                  request.form.get("facilities", ""), request.form.get("rules", ""), request.form.get("contact_phone", ""),
                      request.form.get("contact_email", ""), now(), hostel_id))
        store_photos(db, user["id"], request.files.getlist("photos"), hostel_id=hostel_id)
        db.commit(); db.close()
        flash("Accommodation information updated.", "success")
        return redirect(url_for("admin_dashboard" if user["role"] == "admin" else "manager_dashboard"))
    db.close()
    return render_template("hostel_form.html", hostel=hostel)


@app.route("/manager/hostel/<int:hostel_id>/rooms", methods=["POST"])
@login_required
@role_required("manager")
def add_room(hostel_id):
    db = get_db()
    owned = db.execute("SELECT 1 FROM hostels WHERE id=? AND manager_id=?",
                       (hostel_id,session["user_id"])).fetchone()
    if not owned:
        db.close()
        abort(403)
    room_type = required_form_value(request.form, "room_type")
    total = safe_int(request.form.get("total_rooms"), default=None, minimum=None)
    available = safe_int(request.form.get("available_rooms"), default=None, minimum=None)
    room_price = safe_float(request.form.get("price"), default=None, minimum=None)
    room_period = required_form_value(request.form, "price_period", "month")
    if (
        not room_type
        or total is None
        or available is None
        or room_price is None
        or total < 0
        or available < 0
        or available > total
        or room_price < 0
        or room_period not in {"month", "semester", "year"}
    ):
        db.close()
        flash("Enter a valid room type, price, and inventory.", "danger")
        return redirect(url_for("manager_dashboard"))
    total, available, occupied = normalize_room_inventory(total, available)
    room_cur = db.execute("""INSERT INTO rooms(hostel_id,room_type,price,price_period,description,total_rooms,available_rooms,occupied_rooms,updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
               (hostel_id,room_type,room_price,room_period,
                request.form.get("room_description", ""),total,available,occupied,now()))
    record_price(db, room_cur.lastrowid, room_price, room_period)
    db.commit(); db.close()
    return redirect(url_for("manager_dashboard"))


@app.route("/manager/room/<int:room_id>/update", methods=["POST"])
@login_required
@role_required("manager")
def update_room(room_id):
    db = get_db()
    room = db.execute("""SELECT r.* FROM rooms r JOIN hostels h ON h.id=r.hostel_id
                         WHERE r.id=? AND h.manager_id=?""", (room_id, session["user_id"])).fetchone()
    if not room:
        db.close(); abort(403)
    total = safe_int(request.form.get("total_rooms"), default=None, minimum=None)
    available = safe_int(request.form.get("available_rooms"), default=None, minimum=None)
    occupied_value = request.form.get("occupied_rooms")
    if occupied_value is not None:
        occupied = safe_int(occupied_value, default=None, minimum=None)
    elif total is not None and available is not None:
        occupied = total - available
    else:
        occupied = None
    price = safe_float(request.form.get("price"), default=None, minimum=None)
    period = required_form_value(request.form, "price_period", room["price_period"])
    if (
        total is None
        or available is None
        or occupied is None
        or price is None
        or total < 0
        or available < 0
        or occupied < 0
        or available + occupied > total
        or price < 0
        or period not in {"month", "semester", "year"}
    ):
        db.close()
        flash("Enter a valid non-negative room price and inventory.", "danger")
        return redirect(url_for("manager_dashboard"))
    total, available, occupied = normalize_room_inventory(total, available, occupied)
    db.execute("""UPDATE rooms SET price=?, price_period=?, description=?, total_rooms=?, available_rooms=?, occupied_rooms=?, updated_at=?
                  WHERE id=?""", (price, period,
                  request.form.get("room_description", room["description"] or ""), total, available, occupied, now(), room_id))
    if price != room["price"] or period != room["price_period"]:
        record_price(db, room_id, price, period)
    db.commit(); db.close()
    flash("Room availability and price updated.", "success")
    return redirect(url_for("manager_dashboard"))


@app.route("/manager/room/<int:room_id>/delete", methods=["POST"])
@login_required
@role_required("manager")
def delete_room(room_id):
    db = get_db()
    room = db.execute("""SELECT r.id, h.manager_id FROM rooms r JOIN hostels h ON h.id=r.hostel_id
                         WHERE r.id=? AND h.manager_id=?""", (room_id, session["user_id"])).fetchone()
    if not room:
        db.close(); abort(403)
    booking = db.execute(
        "SELECT 1 FROM bookings WHERE room_id=? LIMIT 1",
        (room_id,),
    ).fetchone()
    if booking:
        db.close()
        flash("This room type has booking history and cannot be permanently removed.", "warning")
        return redirect(url_for("manager_dashboard"))
    photos = db.execute("SELECT path FROM photos WHERE room_id=?", (room_id,)).fetchall()
    for photo in photos:
        delete_photo_file(photo["path"])
    db.execute("DELETE FROM rooms WHERE id=?", (room_id,))
    db.commit(); db.close()
    flash("Room type removed.", "success")
    return redirect(url_for("manager_dashboard"))


@app.route("/manager/room/<int:room_id>/photos", methods=["POST"])
@login_required
@role_required("manager")
def upload_room_photos(room_id):
    db = get_db()
    room = db.execute("""SELECT r.*, h.manager_id FROM rooms r JOIN hostels h ON h.id=r.hostel_id
                         WHERE r.id=?""", (room_id,)).fetchone()
    if not room:
        db.close(); abort(404)
    if room["manager_id"] != session["user_id"]:
        db.close(); abort(403)
    saved = store_photos(db, session["user_id"], request.files.getlist("photos"),
                         hostel_id=room["hostel_id"], room_id=room_id)
    db.commit(); db.close()
    flash(f"{len(saved)} room photo(s) uploaded." if saved else "Choose one or more pictures to upload.",
          "success" if saved else "warning")
    return redirect(url_for("manager_dashboard"))


@app.route("/photos/upload", methods=["POST"])
@login_required
def upload_my_photos():
    db = get_db()
    saved = store_photos(db, session["user_id"], request.files.getlist("photos"))
    db.commit(); db.close()
    if saved:
        flash(f"{len(saved)} photo(s) uploaded.", "success")
    else:
        flash("Choose one or more pictures to upload.", "warning")
    return redirect(safe_referrer("dashboard"))


@app.route("/manager/hostel/<int:hostel_id>/photos", methods=["POST"])
@login_required
@role_required("manager")
def upload_hostel_photos(hostel_id):
    user = current_user()
    db = get_db()
    hostel = db.execute("SELECT * FROM hostels WHERE id=?", (hostel_id,)).fetchone()
    if not hostel:
        db.close(); abort(404)
    if user["role"] != "admin" and hostel["manager_id"] != user["id"]:
        db.close(); abort(403)
    saved = store_photos(db, user["id"], request.files.getlist("photos"), hostel_id=hostel_id)
    db.commit(); db.close()
    if saved:
        flash(f"{len(saved)} hostel photo(s) uploaded.", "success")
    else:
        flash("Choose one or more pictures to upload.", "warning")
    if user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("manager_dashboard"))


@app.route("/photos/<int:photo_id>/delete", methods=["POST"])
@login_required
def delete_photo(photo_id):
    user = current_user()
    db = get_db()
    photo = db.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not photo:
        db.close(); abort(404)
    allowed = photo["owner_id"] == user["id"] or user["role"] == "admin"
    if photo["hostel_id"] and user["role"] == "manager":
        owned = db.execute("SELECT 1 FROM hostels WHERE id=? AND manager_id=?",
                           (photo["hostel_id"], user["id"])).fetchone()
        allowed = allowed or bool(owned)
    if not allowed:
        db.close(); abort(403)
    delete_photo_file(photo["path"])
    db.execute("DELETE FROM photos WHERE id=?", (photo_id,))
    if photo["hostel_id"]:
        next_cover = db.execute("SELECT path FROM photos WHERE hostel_id=? AND media_type='image' ORDER BY created_at DESC LIMIT 1", (photo["hostel_id"],)).fetchone()
        db.execute("UPDATE hostels SET image_url=?, updated_at=? WHERE id=? AND image_url=?", (next_cover["path"] if next_cover else None, now(), photo["hostel_id"], photo["path"]))
    db.commit(); db.close()
    flash("Photo removed.", "success")
    return redirect(safe_referrer("dashboard"))


@app.errorhandler(413)
def too_large(error):
    app.logger.warning("Rejected oversized request: %s", error)
    flash("Those files are too large. Please upload smaller pictures.", "danger")
    return redirect(safe_referrer("dashboard"))


@app.route("/admin")
@login_required
@role_required("admin")
def admin_dashboard():
    db = get_db()
    stats = {
        "users": db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
        "students": db.execute("SELECT COUNT(*) c FROM users WHERE role='student'").fetchone()["c"],
        "managers": db.execute("SELECT COUNT(*) c FROM users WHERE role='manager'").fetchone()["c"],
        "listings": db.execute("SELECT COUNT(*) c FROM hostels").fetchone()["c"],
        "verified": db.execute("SELECT COUNT(*) c FROM hostels WHERE verified=1").fetchone()["c"],
        "reports": db.execute("SELECT COUNT(*) c FROM reports WHERE status='open'").fetchone()["c"],
        "revenue": db.execute("SELECT COALESCE(SUM(amount),0) c FROM bookings WHERE status='paid'").fetchone()["c"]
    }
    pending = db.execute("""SELECT h.*, u.full_name manager_name, u.email manager_email
                            FROM hostels h JOIN users u ON u.id=h.manager_id
                            WHERE h.approval_status='pending' ORDER BY h.created_at DESC""").fetchall()
    landlords = db.execute("""SELECT id, full_name, email, phone, institution, approval_status, created_at
                              FROM users WHERE role='manager' ORDER BY created_at DESC""").fetchall()
    users = db.execute("SELECT id, full_name, email, role, approval_status, created_at FROM users ORDER BY created_at DESC").fetchall()
    reports = db.execute("""SELECT r.*, h.name hostel_name, u.full_name reporter_name
                            FROM reports r JOIN hostels h ON h.id=r.hostel_id
                            LEFT JOIN users u ON u.id=r.reporter_id
                            WHERE r.status='open' ORDER BY r.created_at DESC""").fetchall()
    photos = db.execute("""SELECT * FROM photos WHERE owner_id=? AND hostel_id IS NULL
                           ORDER BY created_at DESC""", (session["user_id"],)).fetchall()
    hostels = db.execute("""SELECT h.*, u.full_name manager_name
                            FROM hostels h JOIN users u ON u.id=h.manager_id
                            ORDER BY h.created_at DESC""").fetchall()
    stale_hostels = [hostel for hostel in hostels if is_stale(hostel["updated_at"] or hostel["created_at"])]
    hostel_photos =      db.execute("SELECT * FROM photos WHERE hostel_id IS NOT NULL ORDER BY created_at DESC").fetchall()
    photos_by_hostel = {}
    for photo in hostel_photos:
        photos_by_hostel.setdefault(photo["hostel_id"], []).append(photo)
    db.close()
    return render_template("admin_dashboard.html", stats=stats, pending=pending, reports=reports,
                           landlords=landlords, users=users, photos=photos, hostels=hostels,
                           stale_hostels=stale_hostels, photos_by_hostel=photos_by_hostel)


@app.route("/admin/hostel/<int:hostel_id>/verify", methods=["POST"])
@login_required
@role_required("admin")
def verify_hostel(hostel_id):
    db = get_db()
    db.execute("UPDATE hostels SET verified=1, approval_status='approved' WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Accommodation listing approved.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/landlord/<int:user_id>/<action>", methods=["POST"])
@login_required
@role_required("admin")
def update_landlord_status(user_id, action):
    if action not in ("approve", "suspend", "restore"):
        abort(404)
    status = "approved" if action in ("approve", "restore") else "suspended"
    db = get_db()
    db.execute("UPDATE users SET approval_status=? WHERE id=? AND role='manager'", (status, user_id))
    db.commit(); db.close()
    flash(f"Landlord account {status}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/hostel/<int:hostel_id>/reject", methods=["POST"])
@login_required
@role_required("admin")
def reject_hostel(hostel_id):
    db = get_db()
    db.execute("UPDATE hostels SET verified=0, approval_status='rejected' WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Accommodation listing rejected.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/hostel/<int:hostel_id>/hide", methods=["POST"])
@login_required
@role_required("admin")
def hide_hostel(hostel_id):
    db = get_db()
    db.execute("UPDATE hostels SET verified=0, approval_status='hidden' WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Listing hidden from public search.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/hostel/<int:hostel_id>/restore", methods=["POST"])
@login_required
@role_required("admin")
def restore_hostel(hostel_id):
    db = get_db()
    db.execute("UPDATE hostels SET verified=1, approval_status='approved' WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Listing restored to public search.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/hostel/<int:hostel_id>/remove", methods=["POST"])
@login_required
@role_required("admin")
def remove_hostel(hostel_id):
    db = get_db()
    hostel = db.execute("SELECT id FROM hostels WHERE id=?", (hostel_id,)).fetchone()
    if not hostel:
        db.close()
        abort(404)
    booking = db.execute(
        """SELECT 1 FROM bookings b JOIN rooms r ON r.id=b.room_id
           WHERE r.hostel_id=? LIMIT 1""",
        (hostel_id,),
    ).fetchone()
    if booking:
        db.close()
        flash("This listing has booking history and cannot be permanently removed.", "warning")
        return redirect(url_for("admin_dashboard"))
    photos = db.execute("SELECT path FROM photos WHERE hostel_id=?", (hostel_id,)).fetchall()
    for photo in photos:
        delete_photo_file(photo["path"])
    db.execute("DELETE FROM hostels WHERE id=?", (hostel_id,))
    db.commit(); db.close()
    flash("Listing removed.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/report/<int:report_id>/close", methods=["POST"])
@login_required
@role_required("admin")
def close_report(report_id):
    db = get_db()
    db.execute("UPDATE reports SET status='closed' WHERE id=?", (report_id,))
    db.commit(); db.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/analytics")
@login_required
@role_required("admin","manager")
def analytics():
    db = get_db()
    region_data = db.execute("""SELECT h.region, ROUND(AVG(r.price),2) avg_price,
                                       SUM(r.total_rooms) total_rooms,
                                       SUM(r.available_rooms) available_rooms
                                FROM hostels h JOIN rooms r ON r.hostel_id=h.id
                                WHERE h.verified=1 GROUP BY h.region ORDER BY avg_price DESC""").fetchall()
    room_data = db.execute("""SELECT room_type, ROUND(AVG(price),2) avg_price,
                                     SUM(total_rooms) total_rooms, SUM(available_rooms) available_rooms
                              FROM rooms GROUP BY room_type ORDER BY avg_price""").fetchall()
    db.close()
    return render_template("analytics.html", region_data=region_data, room_data=room_data)


@app.errorhandler(403)
def forbidden(error):
    return render_template("error.html", code=error.code, message="You do not have permission to view this page."), error.code


@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", code=error.code, message="Page not found."), error.code


if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=8080, debug=False)
