import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import app as app_module
from app import app, get_db
from app import media_url


class AccommodationFilterTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path = app_module.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        app_module.DB_PATH = Path(self.temp_dir.name) / "accommodation.db"
        app_module.init_db()
        self.client = app.test_client()
        self.csrf_token = "test-csrf-token"
        with self.client.session_transaction() as session:
            session["_csrf_token"] = self.csrf_token

    def tearDown(self):
        app_module.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def post(self, path, **kwargs):
        data = kwargs.pop("data", None) or {}
        if isinstance(data, dict):
            data.setdefault("_csrf_token", self.csrf_token)
        return self.client.open(path, method="POST", data=data, **kwargs)

    def api_csrf_headers(self):
        response = self.client.get("/api/auth/csrf")
        return {"X-CSRF-Token": response.get_json()["csrf_token"]}

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post("/report/1", data={"reason": "Outdated"})
        self.assertEqual(response.status_code, 400)

    def test_logout_requires_post(self):
        response = self.client.get("/logout")
        self.assertEqual(response.status_code, 405)

    def test_api_login_uses_existing_session_and_returns_safe_user(self):
        response = self.client.post(
            "/api/auth/login",
            json={"email": "STUDENT@HOSTELCONNECT.LOCAL", "password": "student123"},
            headers={
                "Origin": "http://127.0.0.1:3000",
                **self.api_csrf_headers(),
            },
        )

        self.assertEqual(response.status_code, 200)
        user = response.get_json()["user"]
        self.assertEqual(user["email"], "student@hostelconnect.local")
        self.assertEqual(user["role"], "student")
        self.assertNotIn("password", user)
        self.assertNotIn("password_hash", user)
        self.assertEqual(
            response.headers["Access-Control-Allow-Origin"],
            "http://127.0.0.1:3000",
        )
        self.assertEqual(response.headers["Access-Control-Allow-Credentials"], "true")
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

    def test_api_login_rejects_invalid_credentials(self):
        response = self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "incorrect"},
            headers=self.api_csrf_headers(),
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json(), {"error": "Invalid email or password."})
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_api_session_me_and_logout(self):
        anonymous = self.client.get("/api/auth/me")
        self.assertEqual(anonymous.status_code, 401)

        login = self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(login.status_code, 200)

        me = self.client.get("/api/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["user"]["email"], "student@hostelconnect.local")

        logout = self.client.post(
            "/api/auth/logout",
            json={},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_api_student_registration_and_duplicate_email(self):
        payload = {
            "full_name": "API Student",
            "email": "api-student@example.com",
            "password": "long-password",
            "phone": "0240000000",
            "gender": "female",
        }
        response = self.client.post(
            "/api/auth/student/register",
            json=payload,
            headers=self.api_csrf_headers(),
        )

        self.assertEqual(response.status_code, 201)
        user = response.get_json()["user"]
        self.assertEqual(user["role"], "student")
        self.assertEqual(user["institution"], "")
        self.assertNotIn("password_hash", user)
        self.assertEqual(self.client.get("/api/auth/me").get_json()["user"]["id"], user["id"])
        duplicate = self.client.post(
            "/api/auth/student/register",
            json=payload,
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_api_hostel_listing_room_availability_and_detail(self):
        listing = self.client.get("/api/hostels?room_type=Single")
        self.assertEqual(listing.status_code, 200)
        hostels = listing.get_json()["hostels"]
        self.assertTrue(hostels)
        self.assertTrue(hostels[0]["rooms"])
        room_id = hostels[0]["rooms"][0]["id"]
        availability = self.client.get(f"/api/rooms/{room_id}/availability")
        self.assertEqual(availability.status_code, 200)
        self.assertIn("available_rooms", availability.get_json()["room"])

        unauthenticated_detail = self.client.get(f"/api/hostels/{hostels[0]['id']}")
        self.assertEqual(unauthenticated_detail.status_code, 401)
        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        detail = self.client.get(f"/api/hostels/{hostels[0]['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.get_json()["hostel"]["id"], hostels[0]["id"])

    def test_api_booking_history_creation_and_pending_cancellation(self):
        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        db = get_db()
        room = db.execute(
            """SELECT r.id, r.available_rooms FROM rooms r
               JOIN hostels h ON h.id=r.hostel_id
               WHERE h.verified=1 AND h.approval_status='approved'
                 AND r.available_rooms > 0
               ORDER BY r.id LIMIT 1"""
        ).fetchone()
        db.close()
        payload = {
            "room_id": room["id"],
            "full_name": "Demo Student",
            "phone": "0200000002",
            "email": "student@hostelconnect.local",
            "rooms_requested": 1,
            "move_in_date": (date.today() + timedelta(days=14)).isoformat(),
            "payment_period": "semester",
            "message": "API booking test",
        }

        created = self.client.post(
            "/api/bookings",
            json=payload,
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(created.status_code, 201)
        booking = created.get_json()["booking"]
        self.assertEqual(booking["status"], "pending")
        history = self.client.get("/api/bookings")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.get_json()["bookings"][0]["booking_reference"], booking["booking_reference"])

        cancelled = self.client.post(
            f"/api/bookings/{booking['booking_reference']}/cancel",
            json={},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.get_json()["status"], "cancelled")
        self.assertEqual(self.client.get("/api/bookings").get_json()["bookings"][0]["status"], "cancelled")

    def test_api_approved_booking_cancellation_restores_inventory(self):
        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        db = get_db()
        room = db.execute(
            """SELECT r.id, r.available_rooms, r.occupied_rooms
               FROM rooms r JOIN hostels h ON h.id=r.hostel_id
               WHERE h.verified=1 AND h.approval_status='approved'
                 AND r.available_rooms > 1
               ORDER BY r.id LIMIT 1"""
        ).fetchone()
        db.close()
        created = self.client.post(
            "/api/bookings",
            json={
                "room_id": room["id"],
                "full_name": "Demo Student",
                "phone": "0200000002",
                "email": "student@hostelconnect.local",
                "rooms_requested": 1,
                "move_in_date": (date.today() + timedelta(days=14)).isoformat(),
                "payment_period": "month",
                "message": "",
            },
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(created.status_code, 201)
        reference = created.get_json()["booking"]["booking_reference"]
        db = get_db()
        db.execute(
            "UPDATE bookings SET status='approved' WHERE booking_reference=?",
            (reference,),
        )
        db.execute(
            "UPDATE rooms SET available_rooms=available_rooms-1, occupied_rooms=occupied_rooms+1 WHERE id=?",
            (room["id"],),
        )
        db.commit()
        db.close()

        cancelled = self.client.post(
            f"/api/bookings/{reference}/cancel",
            json={},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(cancelled.status_code, 200)
        db = get_db()
        restored = db.execute(
            "SELECT available_rooms, occupied_rooms FROM rooms WHERE id=?",
            (room["id"],),
        ).fetchone()
        db.close()
        self.assertEqual(restored["available_rooms"], room["available_rooms"])
        self.assertEqual(restored["occupied_rooms"], room["occupied_rooms"])

    def test_api_booking_history_is_scoped_to_session_student(self):
        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        db = get_db()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        manager = db.execute(
            "SELECT id FROM users WHERE email='manager@hostelconnect.local'"
        ).fetchone()
        room = db.execute(
            "SELECT id, hostel_id FROM rooms ORDER BY id LIMIT 1"
        ).fetchone()
        db.execute(
            """INSERT INTO bookings(
                   room_id, hostel_id, student_id, booking_reference, amount,
                   status, created_at
               ) VALUES(?,?,?,?,?,'pending',?)""",
            (room["id"], room["hostel_id"], manager["id"], "PRIVATE-BOOKING-1", 1, app_module.now()),
        )
        db.commit()
        db.close()

        history = self.client.get("/api/bookings")
        self.assertEqual(history.status_code, 200)
        self.assertNotIn(
            "PRIVATE-BOOKING-1",
            [booking["booking_reference"] for booking in history.get_json()["bookings"]],
        )

    def test_api_booking_requires_student_and_rejects_unavailable_room(self):
        guest_response = self.client.get("/api/bookings")
        self.assertEqual(guest_response.status_code, 401)

        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        db = get_db()
        room = db.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()
        db.execute("UPDATE rooms SET available_rooms=0 WHERE id=?", (room["id"],))
        db.commit()
        db.close()
        response = self.client.post(
            "/api/bookings",
            json={
                "room_id": room["id"],
                "full_name": "Demo Student",
                "phone": "0200000002",
                "email": "student@hostelconnect.local",
                "rooms_requested": 1,
                "move_in_date": (date.today() + timedelta(days=14)).isoformat(),
                "payment_period": "month",
                "message": "",
            },
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(response.status_code, 409)

    def test_api_profile_only_updates_supported_student_fields(self):
        self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
            headers=self.api_csrf_headers(),
        )
        profile = self.client.get("/api/profile")
        self.assertEqual(profile.status_code, 200)
        self.assertNotIn("password_hash", profile.get_json()["profile"])

        update = self.client.patch(
            "/api/profile",
            json={"full_name": "Updated Student", "phone": "0201111111"},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(update.status_code, 200)
        self.assertEqual(update.get_json()["profile"]["full_name"], "Updated Student")
        forbidden = self.client.patch(
            "/api/profile",
            json={"role": "admin"},
            headers=self.api_csrf_headers(),
        )
        self.assertEqual(forbidden.status_code, 400)

    def test_api_login_requires_csrf_token_and_json(self):
        missing_csrf = self.client.post(
            "/api/auth/login",
            json={"email": "student@hostelconnect.local", "password": "student123"},
        )
        not_json = self.client.post(
            "/api/auth/login",
            data="email=student%40hostelconnect.local",
            headers=self.api_csrf_headers(),
        )

        self.assertEqual(missing_csrf.status_code, 400)
        self.assertEqual(missing_csrf.get_json()["error"], "Your session expired. Refresh and try again.")
        self.assertEqual(not_json.status_code, 400)
        self.assertEqual(not_json.get_json()["error"], "Send credentials as JSON.")

    def test_api_csrf_endpoint_returns_token_for_allowed_origin(self):
        response = self.client.get(
            "/api/auth/csrf",
            headers={"Origin": "http://127.0.0.1:3000"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["csrf_token"])
        self.assertEqual(
            response.headers["Access-Control-Allow-Origin"],
            "http://127.0.0.1:3000",
        )

    def test_api_csrf_endpoint_does_not_allow_untrusted_origin(self):
        response = self.client.get(
            "/api/auth/csrf",
            headers={"Origin": "https://untrusted.example"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_html_login_still_uses_existing_login_flow(self):
        response = self.post(
            "/login",
            data={"email": "student@hostelconnect.local", "password": "student123"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/dashboard")
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

    def test_favorite_does_not_redirect_to_external_referrer(self):
        db = get_db()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        hostel = db.execute("SELECT id FROM hostels ORDER BY id LIMIT 1").fetchone()
        db.close()
        with self.client.session_transaction() as session:
            session["user_id"] = student["id"]

        response = self.post(
            f"/favorite/{hostel['id']}",
            headers={"Referer": "https://attacker.example/"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_room_and_hostel_deletion_preserve_booking_history(self):
        db = get_db()
        manager = db.execute(
            "SELECT id FROM users WHERE email='manager@hostelconnect.local'"
        ).fetchone()
        admin = db.execute(
            "SELECT id FROM users WHERE email='admin@hostelconnect.local'"
        ).fetchone()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        room = db.execute(
            """SELECT r.id, h.id hostel_id FROM rooms r
               JOIN hostels h ON h.id=r.hostel_id
               WHERE h.manager_id=? ORDER BY r.id LIMIT 1""",
            (manager["id"],),
        ).fetchone()
        reference = "DELETE-GUARD-TEST-001"
        db.execute(
            """INSERT INTO bookings(
                   room_id, hostel_id, student_id, booking_reference, amount, status, created_at
               ) VALUES(?,?,?,?,?,'pending',?)""",
            (
                room["id"],
                room["hostel_id"],
                student["id"],
                reference,
                500,
                app_module.now(),
            ),
        )
        db.commit()
        db.close()

        with self.client.session_transaction() as session:
            session["user_id"] = manager["id"]
        room_response = self.post(
            f"/manager/room/{room['id']}/delete",
            follow_redirects=True,
        )
        self.assertIn(b"has booking history", room_response.data)
        hostel_response = self.post(
            f"/manager/hostel/{room['hostel_id']}/delete",
            follow_redirects=True,
        )
        self.assertIn(b"has booking history", hostel_response.data)

        with self.client.session_transaction() as session:
            session["user_id"] = admin["id"]
        admin_response = self.post(
            f"/admin/hostel/{room['hostel_id']}/remove",
            follow_redirects=True,
        )
        self.assertIn(b"has booking history", admin_response.data)

        db = get_db()
        booking = db.execute(
            "SELECT booking_reference FROM bookings WHERE booking_reference=?",
            (reference,),
        ).fetchone()
        room_exists = db.execute(
            "SELECT 1 FROM rooms WHERE id=?",
            (room["id"],),
        ).fetchone()
        hostel_exists = db.execute(
            "SELECT 1 FROM hostels WHERE id=?",
            (room["hostel_id"],),
        ).fetchone()
        db.close()
        self.assertIsNotNone(booking)
        self.assertIsNotNone(room_exists)
        self.assertIsNotNone(hostel_exists)

    def test_home_page_combined_room_type_and_price_filters(self):
        response = self.client.get('/?room_type=Single&max_price=800')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Sunrise Hostel', response.data)

    def test_room_type_price_filter_applies_to_selected_room_type(self):
        response = self.client.get('/?room_type=Single&max_price=700')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'Sunrise Hostel', response.data)

    def test_home_page_handles_invalid_numeric_filters(self):
        response = self.client.get('/?room_type=Single&min_price=abc&max_price=xyz')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'HostelConnect', response.data)

    def test_remote_listing_images_keep_online_url_and_offline_fallback(self):
        with app.test_request_context():
            self.assertEqual(media_url("https://example.com/hostel.jpg"), "https://example.com/hostel.jpg")
            self.assertEqual(media_url(None), "/static/offline-cover.svg")

        page = self.client.get("/")
        self.assertIn(b"OFFLINE_COVER_URL", page.data)
        self.assertIn(b"document.addEventListener", page.data)

        with self.client.get("/static/offline-cover.svg") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"<svg", response.data)

    def test_booking_rejects_invalid_room_count(self):
        response = self.post(
            '/book/1',
            data={
                'full_name': 'Ada Doe',
                'phone': '0240000000',
                'email': 'ada@example.com',
                'move_in_date': (date.today() + timedelta(days=14)).isoformat(),
                'payment_period': 'semester',
                'rooms_requested': 'invalid',
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Enter valid booking details", response.data)
        db = get_db()
        booking = db.execute(
            "SELECT 1 FROM bookings WHERE student_email=?",
            ("ada@example.com",),
        ).fetchone()
        db.close()
        self.assertIsNone(booking)

    def test_booking_rejects_past_move_in_date(self):
        response = self.post(
            "/book/1",
            data={
                "full_name": "Ada Doe",
                "phone": "0240000000",
                "email": "past-date@example.com",
                "move_in_date": (date.today() - timedelta(days=1)).isoformat(),
                "payment_period": "semester",
                "rooms_requested": "1",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"choose a future move-in date", response.data)
        db = get_db()
        booking = db.execute(
            "SELECT 1 FROM bookings WHERE student_email=?",
            ("past-date@example.com",),
        ).fetchone()
        db.close()
        self.assertIsNone(booking)

    def test_booking_rejects_noncanonical_move_in_date(self):
        response = self.post(
            "/book/1",
            data={
                "full_name": "Ada Doe",
                "phone": "0240000000",
                "email": "invalid-date@example.com",
                "move_in_date": "20261115",
                "payment_period": "semester",
                "rooms_requested": "1",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"choose a future move-in date", response.data)

    def test_registration_rejects_short_password(self):
        response = self.post(
            "/register",
            data={
                "full_name": "New Manager",
                "email": "new-manager@example.com",
                "password": "short",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"at least 8 characters", response.data)
        db = get_db()
        user = db.execute(
            "SELECT 1 FROM users WHERE email=?",
            ("new-manager@example.com",),
        ).fetchone()
        db.close()
        self.assertIsNone(user)

    def test_student_signup_creates_student_account(self):
        response = self.post(
            "/student/signup",
            data={
                "full_name": "New Student",
                "email": "new-student@example.com",
                "password": "student-password",
                "phone": "0240000000",
                "institution": "University of Ghana",
                "gender": "female",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        db = get_db()
        user = db.execute(
            "SELECT id, role, institution, phone, gender FROM users WHERE email=?",
            ("new-student@example.com",),
        ).fetchone()
        db.close()
        self.assertIsNotNone(user)
        self.assertEqual(user["role"], "student")
        self.assertEqual(user["institution"], "University of Ghana")
        self.assertEqual(user["phone"], "0240000000")
        self.assertEqual(user["gender"], "female")

    def test_homepage_shows_student_signup_link(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Student sign up', response.data)
        self.assertIn(b'href="/student/signup"', response.data)

    def test_anonymous_hostel_details_redirect_to_student_signup(self):
        db = get_db()
        hostel = db.execute("SELECT id FROM hostels ORDER BY id LIMIT 1").fetchone()
        db.close()

        response = self.client.get(f"/hostel/{hostel['id']}")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/student/signup")

    def test_student_can_view_hostel_details_after_signing_in(self):
        db = get_db()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        hostel = db.execute("SELECT id FROM hostels ORDER BY id LIMIT 1").fetchone()
        db.close()
        with self.client.session_transaction() as session:
            session["user_id"] = student["id"]

        response = self.client.get(f"/hostel/{hostel['id']}")

        self.assertEqual(response.status_code, 200)

    def test_booking_rejects_room_count_above_available_inventory(self):
        db = get_db()
        room = db.execute(
            """SELECT r.id, r.available_rooms FROM rooms r
               WHERE r.available_rooms > 0 ORDER BY r.available_rooms LIMIT 1"""
        ).fetchone()
        available_rooms = room["available_rooms"]
        room_id = room["id"]
        db.close()

        response = self.post(
            f"/book/{room_id}",
            data={
                "full_name": "Avery Student",
                "phone": "0240000000",
                "email": "inventory-check@example.com",
                "move_in_date": (date.today() + timedelta(days=14)).isoformat(),
                "payment_period": "semester",
                "rooms_requested": str(available_rooms + 1),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"requested number of rooms is no longer available", response.data)
        db = get_db()
        booking = db.execute(
            "SELECT 1 FROM bookings WHERE student_email=?",
            ("inventory-check@example.com",),
        ).fetchone()
        db.close()
        self.assertIsNone(booking)

    def test_manager_dashboard_counts_views_once_per_hostel(self):
        db = get_db()
        manager = db.execute(
            "SELECT id FROM users WHERE email='manager@hostelconnect.local'"
        ).fetchone()
        manager_id = manager["id"]
        before = db.execute(
            """SELECT COUNT(*) listings, COALESCE(SUM(view_count), 0) views
               FROM hostels WHERE manager_id=?""",
            (manager_id,),
        ).fetchone()
        room_totals = db.execute(
            """SELECT COALESCE(SUM(r.total_rooms), 0) total,
                      COALESCE(SUM(r.available_rooms), 0) available,
                      COALESCE(SUM(r.occupied_rooms), 0) occupied
               FROM rooms r JOIN hostels h ON h.id=r.hostel_id
               WHERE h.manager_id=?""",
            (manager_id,),
        ).fetchone()
        cursor = db.execute(
            """INSERT INTO hostels(manager_id, name, region, city, created_at, view_count)
               VALUES(?, 'Stats Regression Hostel', 'Ashanti Region', 'Kumasi', ?, 17)""",
            (manager_id, app_module.now()),
        )
        hostel_id = cursor.lastrowid
        db.executemany(
            """INSERT INTO rooms(hostel_id, room_type, price, total_rooms,
                                 available_rooms, occupied_rooms)
               VALUES(?, ?, 500, ?, ?, ?)""",
            [
                (hostel_id, "Single", 3, 2, 1),
                (hostel_id, "Shared", 2, 1, 1),
            ],
        )
        db.commit()
        db.close()

        with self.client.session_transaction() as session:
            session["user_id"] = manager_id
        response = self.client.get("/manager")

        self.assertEqual(response.status_code, 200)
        expected_stats = {
            "Listings": before["listings"] + 1,
            "Total rooms": room_totals["total"] + 5,
            "Available": room_totals["available"] + 3,
            "Occupied": room_totals["occupied"] + 2,
            "Views": before["views"] + 17,
        }
        for label, value in expected_stats.items():
            self.assertIn(
                f"<strong>{value}</strong><span>{label}</span>".encode(),
                response.data,
            )

    def test_manager_post_with_invalid_price_does_not_create_listing(self):
        with self.client.session_transaction() as session:
            session['user_id'] = 2

        response = self.post(
            '/manager/hostel/new',
            data={
                'name': 'New Test Hostel',
                'city': 'Accra',
                'room_type': 'Single',
                'price': 'invalid',
                'total_rooms': '3',
                'available_rooms': '2',
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'Enter a valid non-negative room price and inventory.', response.data)
        self.assertIn(b'value="invalid"', response.data)
        db = get_db()
        hostel = db.execute(
            "SELECT 1 FROM hostels WHERE name='New Test Hostel'"
        ).fetchone()
        db.close()
        self.assertIsNone(hostel)

    def test_manager_can_accept_booking_and_see_student_details(self):
        db = get_db()
        manager = db.execute(
            "SELECT id FROM users WHERE email='manager@hostelconnect.local'"
        ).fetchone()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        room = db.execute(
            """SELECT r.id, r.available_rooms, r.occupied_rooms
               FROM rooms r JOIN hostels h ON h.id=r.hostel_id
               WHERE h.manager_id=? AND r.available_rooms > 0
               ORDER BY r.id LIMIT 1""",
            (manager['id'],),
        ).fetchone()
        room_id = room['id']
        original_available = room['available_rooms']
        original_occupied = room['occupied_rooms']
        db.close()

        with self.client.session_transaction() as session:
            session['user_id'] = student['id']
        booking_response = self.post(
            f'/book/{room_id}',
            data={
                'full_name': 'Avery Booking Student',
                'phone': '0241234567',
                'email': 'avery@example.com',
                'move_in_date': (date.today() + timedelta(days=14)).isoformat(),
                'payment_period': 'semester',
                'rooms_requested': '1',
                'message': 'Please contact me about move-in.',
            },
            follow_redirects=False,
        )
        self.assertEqual(booking_response.status_code, 302)
        booking_reference = booking_response.headers['Location'].rsplit('/', 1)[-1]
        db = get_db()
        booking = db.execute(
            "SELECT id FROM bookings WHERE booking_reference=?",
            (booking_reference,),
        ).fetchone()
        booking_id = booking['id']
        db.close()

        try:
            with self.client.session_transaction() as session:
                session['user_id'] = student['id']

            pending_response = self.client.get('/dashboard')
            self.assertEqual(pending_response.status_code, 200)
            self.assertIn(b'PENDING', pending_response.data)
            self.assertIn(b'waiting for the hostel manager', pending_response.data)

            with self.client.session_transaction() as session:
                session['user_id'] = manager['id']

            response = self.post(
                f'/manager/booking/{booking_id}/accept',
                follow_redirects=True,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Booking request accepted.', response.data)
            self.assertIn(b'Avery Booking Student', response.data)
            self.assertIn(b'0241234567', response.data)
            self.assertIn(b'avery@example.com', response.data)
            self.assertIn(b'APPROVED', response.data)

            db = get_db()
            accepted_booking = db.execute(
                "SELECT status FROM bookings WHERE id=?",
                (booking_id,),
            ).fetchone()
            updated_room = db.execute(
                "SELECT available_rooms, occupied_rooms FROM rooms WHERE id=?",
                (room_id,),
            ).fetchone()
            db.close()
            self.assertEqual(accepted_booking['status'], 'approved')
            self.assertEqual(updated_room['available_rooms'], original_available - 1)
            self.assertEqual(updated_room['occupied_rooms'], original_occupied + 1)

            with self.client.session_transaction() as session:
                session['user_id'] = student['id']
            student_dashboard = self.client.get('/dashboard')
            self.assertEqual(student_dashboard.status_code, 200)
            self.assertIn(b'ACCEPTED', student_dashboard.data)
            self.assertIn(b'booking has been accepted', student_dashboard.data)
            self.assertIn(booking_reference.encode(), student_dashboard.data)
        finally:
            db = get_db()
            db.execute("DELETE FROM bookings WHERE id=?", (booking_id,))
            db.execute(
                "UPDATE rooms SET available_rooms=?, occupied_rooms=? WHERE id=?",
                (original_available, original_occupied, room_id),
            )
            db.commit()
            db.close()

    def test_manager_can_reject_booking_request(self):
        db = get_db()
        manager = db.execute(
            "SELECT id FROM users WHERE email='manager@hostelconnect.local'"
        ).fetchone()
        student = db.execute(
            "SELECT id FROM users WHERE email='student@hostelconnect.local'"
        ).fetchone()
        room = db.execute(
            """SELECT r.id FROM rooms r JOIN hostels h ON h.id=r.hostel_id
               WHERE h.manager_id=? AND r.available_rooms > 0
               ORDER BY r.id LIMIT 1""",
            (manager['id'],),
        ).fetchone()
        db.close()

        with self.client.session_transaction() as session:
            session['user_id'] = student['id']
        booking_response = self.post(
            f'/book/{room["id"]}',
            data={
                'full_name': 'Jordan Booking Student',
                'phone': '0247654321',
                'email': 'jordan@example.com',
                'move_in_date': (date.today() + timedelta(days=14)).isoformat(),
                'payment_period': 'semester',
                'rooms_requested': '1',
            },
            follow_redirects=False,
        )
        booking_reference = booking_response.headers['Location'].rsplit('/', 1)[-1]
        db = get_db()
        booking = db.execute(
            "SELECT id FROM bookings WHERE booking_reference=?",
            (booking_reference,),
        ).fetchone()
        booking_id = booking['id']
        db.close()

        try:
            with self.client.session_transaction() as session:
                session['user_id'] = manager['id']

            response = self.post(
                f'/manager/booking/{booking_id}/reject',
                follow_redirects=True,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Booking request rejected.', response.data)
            self.assertIn(b'REJECTED', response.data)
            db = get_db()
            rejected_booking = db.execute(
                "SELECT status FROM bookings WHERE id=?",
                (booking_id,),
            ).fetchone()
            db.close()
            self.assertEqual(rejected_booking['status'], 'rejected')

            with self.client.session_transaction() as session:
                session['user_id'] = student['id']
            student_dashboard = self.client.get('/dashboard')
            self.assertEqual(student_dashboard.status_code, 200)
            self.assertIn(b'DECLINED', student_dashboard.data)
            self.assertIn(b'booking request', student_dashboard.data)
        finally:
            db = get_db()
            db.execute("DELETE FROM bookings WHERE id=?", (booking_id,))
            db.commit()
            db.close()

    def test_database_initialization_preserves_rooms_and_moderation(self):
        original_db_path = app_module.DB_PATH
        with tempfile.TemporaryDirectory() as directory:
            app_module.DB_PATH = Path(directory) / "accommodation.db"
            try:
                app_module.init_db()
                db = get_db()
                hostel = db.execute(
                    "SELECT id FROM hostels WHERE name='Sunrise Hostel'"
                ).fetchone()
                room = db.execute(
                    """SELECT id, hostel_id FROM rooms
                       WHERE hostel_id=? AND total_rooms > available_rooms
                       ORDER BY id LIMIT 1""",
                    (hostel["id"],),
                ).fetchone()
                student = db.execute(
                    "SELECT id FROM users WHERE email='student@hostelconnect.local'"
                ).fetchone()
                room_ids = [
                    row["id"]
                    for row in db.execute(
                        "SELECT id FROM rooms WHERE hostel_id=? ORDER BY id",
                        (hostel["id"],),
                    ).fetchall()
                ]
                db.execute(
                    "UPDATE hostels SET approval_status='rejected', verified=0 WHERE id=?",
                    (hostel["id"],),
                )
                db.execute("UPDATE rooms SET occupied_rooms=0 WHERE id=?", (room["id"],))
                db.execute(
                    """INSERT INTO bookings(
                           room_id, hostel_id, student_id, booking_reference, payment_reference,
                           amount, status, created_at
                       ) VALUES(?,?,?,?,?,?, 'pending', ?)""",
                    (
                        room["id"],
                        room["hostel_id"],
                        student["id"],
                        "SH-2026-0001",
                        "SH-2026-0001",
                        800,
                        app_module.now(),
                    ),
                )
                db.commit()
                db.close()

                app_module.init_db()

                db = get_db()
                hostel = db.execute(
                    "SELECT approval_status, verified FROM hostels WHERE name='Sunrise Hostel'"
                ).fetchone()
                actual_room_ids = [
                    row["id"]
                    for row in db.execute(
                        "SELECT id FROM rooms WHERE hostel_id=? ORDER BY id",
                        (room["hostel_id"],),
                    ).fetchall()
                ]
                booking = db.execute(
                    """SELECT booking_reference, payment_reference FROM bookings
                       WHERE student_id=? AND amount=800""",
                    (student["id"],),
                ).fetchone()
                occupied_rooms = db.execute(
                    "SELECT occupied_rooms FROM rooms WHERE id=?", (room["id"],)
                ).fetchone()["occupied_rooms"]
                db.close()

                self.assertEqual(hostel["approval_status"], "rejected")
                self.assertEqual(hostel["verified"], 0)
                self.assertEqual(actual_room_ids, room_ids)
                self.assertIsNotNone(booking)
                self.assertRegex(
                    booking["booking_reference"],
                    r"^[A-Z]{2}-\d{4}-R[0-9a-f]{32}$",
                )
                self.assertEqual(booking["payment_reference"], booking["booking_reference"])
                self.assertEqual(occupied_rooms, 0)
                migrated_reference = booking["booking_reference"]
                app_module.init_db()
                db = get_db()
                persisted_reference = db.execute(
                    """SELECT booking_reference FROM bookings
                       WHERE student_id=? AND amount=800""",
                    (student["id"],),
                ).fetchone()["booking_reference"]
                db.close()
                self.assertEqual(persisted_reference, migrated_reference)
            finally:
                app_module.DB_PATH = original_db_path


if __name__ == '__main__':
    unittest.main()
