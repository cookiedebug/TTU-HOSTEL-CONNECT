# TTU Hostel Connect

TTU Hostel Connect is a Flask and SQLite accommodation portal for students of Takoradi Technical University. Private hostel listings are managed by the Private Hostel Coordinator (PHC), who reviews room requests and student concerns.

## Student features

- Search TTU hostel listings by room type and minimum or maximum price in Ghana cedis.
- View listing details, room options, photos, and videos.
- Submit room requests without making a payment. The PHC reviews availability and follows up with the student.
- Send a private complaint or report a listing concern to the PHC. Student name, email, and phone are included for follow-up.
- Track booking requests, complaint acknowledgements, and saved hostels from the student dashboard.

## PHC features

- Coordinator accounts are invite-only; public visitors cannot create listing accounts.
- Review booking requests and contact students using the supplied email and phone number.
- Review complaints and listing reports, and mark each one as seen.
- Add, edit, and delete hostel listings; manage room options; upload and remove hostel photos and videos.

## Run locally

1. Install Python 3.10 or newer.
2. Create and activate a virtual environment:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   ```

3. Install dependencies:

   ```powershell
   pip install -r requirements.txt
   ```

4. Start the app:

   ```powershell
   python app.py
   ```

5. Visit `http://127.0.0.1:8080/`.

The SQLite database is created in `instance/accommodation.db` on first launch. Uploaded media is stored in `static/uploads/`. Both paths are excluded from Git.

## Local demo accounts

The first local database includes demo sign-in accounts:

- PHC: `phc@ttu-hostelconnect.local` / `PHCdemo123!`
- Student: `student@hostelconnect.local` / `student123`
- Administrator: `admin@hostelconnect.local` / `admin123`

These are for local demonstration only. Set unique `HOSTELCONNECT_PHC_EMAIL`, `HOSTELCONNECT_PHC_PASSWORD`, and a stable `HOSTELCONNECT_SECRET_KEY` before deploying the application. Only the configured PHC email can use coordinator pages. A sample environment file is provided as `.env.example`; set these values in the Windows environment before starting Flask. PHC access should only be issued to the designated coordinator.

## Notes

- Prices are entered in Ghana cedis; the displayed billing period is set per room option.
- Hostel submissions made through the coordinator portal are tagged to Takoradi Technical University in Western Region.
- The public interface is scoped to TTU listings. Legacy non-TTU records in an existing database are not shown in student search.
