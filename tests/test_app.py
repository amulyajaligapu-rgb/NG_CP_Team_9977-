import io
import os
import tempfile
import unittest
from datetime import date, timedelta

from PIL import Image

from app import create_app
from models import (
    Claim,
    ContactMessage,
    ContactRequest,
    EmailLog,
    Item,
    ItemQRCode,
    Match,
    Notification,
    QRScanLog,
    ReturnRequest,
    User,
    db,
)
from services.seed import seed_demo_data


def make_test_image_bytes(color=(35, 95, 225)):
    img = Image.new("RGB", (200, 150), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    buf.seek(0)
    return buf


class ReFindEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self.tmp_dir.name, "test_refind.db")
        upload_dir = os.path.join(self.tmp_dir.name, "uploads")
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path}",
                "UPLOAD_FOLDER": upload_dir,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.tmp_dir.cleanup()

    def _register_and_login(self, name="Test User", email="test@student.edu", phone="9999999999", password="Password123"):
        res = self.client.post(
            "/register",
            data={
                "full_name": name,
                "email": email,
                "phone": phone,
                "password": password,
                "confirm_password": password,
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        return res

    def test_public_pages_render(self):
        for route in ["/", "/register", "/login", "/forgot-password", "/search", "/about", "/contact"]:
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, f"Route failed: {route}")

    def test_auth_report_ai_match_claim_and_admin_flow(self):
        # 1. User A reports a Found blue backpack with photo
        self._register_and_login("Finder User", "finder@student.edu")
        res = self.client.post(
            "/report/found",
            data={
                "title": "Blue College Backpack",
                "category": "Bags & Backpacks",
                "description": "Found blue waterproof backpack near library gate",
                "event_date": date.today().isoformat(),
                "location_name": "Central Library",
                "latitude": "28.6139",
                "longitude": "77.2090",
                "safe_contact_method": "Campus Security Desk",
                "contact_info": "Library Desk",
                "hidden_detail": "Secret blue key tag inside small zip pocket",
                "image": (make_test_image_bytes((35, 95, 225)), "blue_bag.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Blue College Backpack", res.data)

        # Logout User A
        self.client.get("/logout", follow_redirects=True)

        # 2. User B registers & reports a matching Lost blue backpack
        self._register_and_login("Owner User", "owner@student.edu")
        res = self.client.post(
            "/report/lost",
            data={
                "title": "Blue Backpack with Physics Notes",
                "category": "Bags & Backpacks",
                "description": "Lost my blue waterproof backpack at library",
                "event_date": date.today().isoformat(),
                "location_name": "Central Library 2nd Floor",
                "latitude": "28.6140",
                "longitude": "77.2091",
                "contact_info": "owner@student.edu",
                "image": (make_test_image_bytes((32, 92, 220)), "my_bag.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"AI Smart Match Score", res.data)
        self.assertIn(b"Image Similarity", res.data)

        with self.app.app_context():
            lost_item = Item.query.filter_by(report_type="lost").first()
            found_item = Item.query.filter_by(report_type="found").first()
            match = Match.query.filter_by(lost_item_id=lost_item.id, found_item_id=found_item.id).first()
            self.assertIsNotNone(match)
            self.assertGreaterEqual(match.overall_score, 80.0)
            self.assertGreaterEqual(match.image_score, 85.0)
            self.assertGreater(Notification.query.count(), 0)
            self.assertGreater(EmailLog.query.count(), 0)
            found_id = found_item.id
            lost_id = lost_item.id

        # 3. Verify AI Match REST API, Distance Calculation & Search API
        api_match = self.client.get(f"/api/items/{lost_id}/matches")
        self.assertEqual(api_match.status_code, 200)
        payload = api_match.get_json()
        self.assertEqual(len(payload["matches"]), 1)
        self.assertGreaterEqual(payload["matches"][0]["scores"]["overall_score"], 80.0)
        self.assertIsNotNone(payload["matches"][0]["distance_km"])
        self.assertIn(b"km away", res.data)

        # 4. Verify AI Classify Preview API
        cls_res = self.client.post(
            "/api/ai/classify",
            data={
                "title": "Leather Wallet",
                "description": "Brown wallet with cards",
                "image": (make_test_image_bytes((110, 62, 34)), "wallet.jpg"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(cls_res.status_code, 200)
        self.assertEqual(cls_res.get_json()["suggested_category"], "Wallet & Cards")

        # 5. Verify hidden_detail is NOT leaked to non-owner, and test secure messaging
        found_view = self.client.get(f"/item/{found_id}")
        self.assertEqual(found_view.status_code, 200)
        self.assertNotIn(b"Secret blue key tag inside small zip pocket", found_view.data)

        msg_res = self.client.post(
            f"/item/{found_id}/message",
            data={"body": "Hi Finder, is the small zip pocket intact?"},
            follow_redirects=True,
        )
        self.assertEqual(msg_res.status_code, 200)
        self.assertIn(b"Hi Finder, is the small zip pocket intact?", msg_res.data)

        # Submit Claim on the Found item
        claim_res = self.client.post(
            f"/item/{found_id}/claim",
            data={
                "matched_item_id": str(lost_id),
                "proof_description": "Contains my Physics notebook inside front pocket.",
                "identifying_marks": "NASA pin on strap",
            },
            follow_redirects=True,
        )
        self.assertEqual(claim_res.status_code, 200)
        self.assertIn(b"Claim submitted", claim_res.data)

        # 6. Verify regular user is blocked from Admin routes, then login as Admin
        blocked = self.client.get("/admin", follow_redirects=True)
        self.assertEqual(blocked.status_code, 200)
        self.assertIn(b"Administrator access is required", blocked.data)

        with self.app.app_context():
            admin = User(full_name="Admin", email="admin@refind.edu", phone="000", is_admin=True)
            admin.set_password("AdminPass1")
            db.session.add(admin)
            db.session.commit()
            claim_id = Claim.query.first().id

        blocked_decision = self.client.post(
            f"/admin/claim/{claim_id}/decision",
            data={"decision": "approved"},
            follow_redirects=True,
        )
        self.assertIn(b"Administrator access is required", blocked_decision.data)

        self.client.get("/logout")
        self.client.post("/login", data={"email": "admin@refind.edu", "password": "AdminPass1"}, follow_redirects=True)
        adm_res = self.client.get("/admin")
        self.assertEqual(adm_res.status_code, 200)
        self.assertIn(b"ReFind Admin Dashboard", adm_res.data)
        self.assertIn(b"Secret blue key tag inside small zip pocket", adm_res.data)

        dec_res = self.client.post(
            f"/admin/claim/{claim_id}/decision",
            data={"decision": "approved", "admin_notes": "Notebook matched"},
            follow_redirects=True,
        )
        self.assertEqual(dec_res.status_code, 200)
        with self.app.app_context():
            c = db.session.get(Claim, claim_id)
            self.assertEqual(c.status, "approved")
            self.assertEqual(c.item.status, "Successfully Returned")
            self.assertIsNotNone(c.item.resolved_at)
            # Finder received +25 for found report + 50 for verified reunion = 75 pts
            finder = User.query.filter_by(email="finder@student.edu").first()
            self.assertEqual(finder.reward_points, 75)

        # 7. Verify QR code SVG, Heatmap, Leaderboard, and Admin User Role/Status toggles
        qr_res = self.client.get(f"/item/{found_id}/qr.svg")
        self.assertEqual(qr_res.status_code, 200)
        self.assertIn("image/svg+xml", qr_res.content_type)
        self.assertIn(b"<svg", qr_res.data)

        hm_res = self.client.get("/heatmap")
        self.assertEqual(hm_res.status_code, 200)
        self.assertIn(b"Lost-Item Location Heatmap", hm_res.data)
        self.assertIn(b"Central Library 2nd Floor", hm_res.data)

        lb_res = self.client.get("/leaderboard")
        self.assertEqual(lb_res.status_code, 200)
        self.assertIn(b"75 pts", lb_res.data)

        with self.app.app_context():
            finder_id = User.query.filter_by(email="finder@student.edu").first().id

        role_res = self.client.post(f"/admin/user/{finder_id}/toggle-admin", follow_redirects=True)
        self.assertEqual(role_res.status_code, 200)
        with self.app.app_context():
            self.assertTrue(db.session.get(User, finder_id).is_admin)

        # 8. Verify English & Telugu Language Switching
        te_res = self.client.get("/set-language/te", follow_redirects=True)
        self.assertEqual(te_res.status_code, 200)
        self.assertIn("హోమ్".encode("utf-8"), te_res.data)
        self.assertIn("లీడర్‌బోర్డ్".encode("utf-8"), te_res.data)

        en_res = self.client.get("/set-language/en", follow_redirects=True)
        self.assertEqual(en_res.status_code, 200)
        self.assertIn(b"Leaderboard", en_res.data)

    def test_seeded_demo_dashboard_search_contact_and_reset(self):
        with self.app.app_context():
            seed_demo_data(self.app.config["UPLOAD_FOLDER"])

        # Demo student login & dashboard
        res = self.client.post("/demo-login/student", follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Aarav Sharma", res.data)

        # Search filters & JSON API
        search_res = self.client.get("/search?q=Backpack&type=lost&category=Bags+%26+Backpacks")
        self.assertEqual(search_res.status_code, 200)
        self.assertIn(b"Cobalt Blue Laptop Backpack", search_res.data)

        api_stats = self.client.get("/api/stats")
        self.assertEqual(api_stats.status_code, 200)
        self.assertGreaterEqual(api_stats.get_json()["total_users"], 4)

        # Contact submission
        contact_res = self.client.post(
            "/contact",
            data={
                "name": "Student Helper",
                "email": "helper@student.edu",
                "subject": "Question",
                "message": "Great platform!",
            },
            follow_redirects=True,
        )
        self.assertEqual(contact_res.status_code, 200)
        with self.app.app_context():
            self.assertEqual(ContactMessage.query.count(), 1)

        # Forgot password request + reset
        self.client.get("/logout")
        fp_res = self.client.post(
            "/forgot-password",
            data={"action": "request", "email": "aarav@student.edu"},
            follow_redirects=True,
        )
        self.assertEqual(fp_res.status_code, 200)
        with self.app.app_context():
            u = User.query.filter_by(email="aarav@student.edu").first()
            self.assertIsNotNone(u.reset_token)
            token = u.reset_token

        reset_res = self.client.post(
            "/forgot-password",
            data={
                "action": "reset",
                "token": token,
                "new_password": "NewPassword99",
                "confirm_password": "NewPassword99",
            },
            follow_redirects=True,
        )
        self.assertEqual(reset_res.status_code, 200)
        self.assertIn(b"Password updated", reset_res.data)

    def test_complete_collection_options_and_email_notifications(self):
        # 1. Sample Finder reports Found item with Option A (Direct Collection)
        self._register_and_login("Finder Sam", "sam@student.edu")
        self.client.post(
            "/report/found",
            data={
                "title": "Black Leather Wallet",
                "category": "Wallet & Cards",
                "description": "Found black leather wallet near main canteen",
                "event_date": date.today().isoformat(),
                "location_name": "Main Canteen",
                "latitude": "28.6150",
                "longitude": "77.2100",
                "return_option": "direct_collection",
                "safe_contact_method": "In-App Relay",
                "collection_location": "Main Gate Security Desk",
                "collection_datetime": "2026-12-15 03:00 PM",
                "return_instructions": "Meet near security desk after verification",
                "hidden_detail": "Has blue library card ending 4421",
                "image": (make_test_image_bytes((40, 40, 45)), "wallet_found.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.client.get("/logout")

        # 2. Sample Owner reports matching Lost item -> triggers Match Email with photo & return method
        self._register_and_login("Owner Maya", "maya@student.edu")
        self.client.post(
            "/report/lost",
            data={
                "title": "Black Leather Wallet with Library Card",
                "category": "Wallet & Cards",
                "description": "Lost my black leather wallet near canteen",
                "event_date": date.today().isoformat(),
                "location_name": "Main Canteen Entrance",
                "latitude": "28.6151",
                "longitude": "77.2101",
                "contact_info": "maya@student.edu",
                "image": (make_test_image_bytes((38, 38, 42)), "wallet_lost.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )

        with self.app.app_context():
            found_item = Item.query.filter_by(report_type="found").first()
            lost_item = Item.query.filter_by(report_type="lost").first()
            self.assertEqual(lost_item.status, "Possible Match Found")
            match_email = EmailLog.query.filter_by(recipient_email="maya@student.edu").first()
            self.assertIsNotNone(match_email)
            self.assertIn("Item Photograph:", match_email.body)
            self.assertIn("Option A", match_email.body)
            self.assertIn("Main Gate Security Desk", match_email.body)
            self.assertIn("2026-12-15 03:00 PM", match_email.body)
            found_id = found_item.id
            lost_id = lost_item.id

        # 3. Owner submits Return Request with hidden identifying details
        rr_res = self.client.post(
            f"/item/{found_id}/return-request",
            data={
                "lost_item_id": str(lost_id),
                "return_option": "delivery_courier",
                "hidden_identifying_details": "Blue library card ending 4421 and photo inside",
                "delivery_address": "Hostel B Room 204",
            },
            follow_redirects=True,
        )
        self.assertEqual(rr_res.status_code, 200)
        self.assertIn(b"Return Requested", rr_res.data)

        with self.app.app_context():
            rr = ReturnRequest.query.first()
            req_id = rr.id
            self.assertFalse(rr.ownership_verified)

        # 4. Unrelated third user cannot see hidden identifying details
        self.client.get("/logout")
        self._register_and_login("Stranger Bob", "bob@student.edu")
        stranger_view = self.client.get(f"/item/{found_id}")
        self.assertNotIn(b"Blue library card ending 4421 and photo inside", stranger_view.data)
        self.client.get("/logout")

        # 5. Cannot mark Successfully Returned before ownership verification
        self.client.post("/login", data={"email": "sam@student.edu", "password": "Password123"})
        blocked_ret = self.client.post(
            f"/return-request/{req_id}/status",
            data={"status": "Successfully Returned"},
            follow_redirects=True,
        )
        self.assertIn(b"Ownership must be verified", blocked_ret.data)

        # 6. Finder verifies ownership & tests Option A (Collection Scheduled), Option B (College Office), Option C (Dispatched -> Delivered -> Successfully Returned)
        acc_res = self.client.post(
            f"/return-request/{req_id}/accept",
            data={
                "return_option": "direct_collection",
                "collection_location": "Main Gate Security Desk",
                "collection_datetime": "2026-12-15 03:00 PM",
                "collection_instructions": "Show college ID at gate",
            },
            follow_redirects=True,
        )
        self.assertEqual(acc_res.status_code, 200)
        self.assertIn(b"Collection Scheduled", acc_res.data)

        # Option B update
        off_res = self.client.post(
            f"/return-request/{req_id}/status",
            data={"status": "Submitted to Lost and Found Office", "collection_location": "Block A Lost & Found Office"},
            follow_redirects=True,
        )
        self.assertIn(b"Submitted to Lost and Found Office", off_res.data)

        # Option C Dispatch -> Delivered -> Successfully Returned
        disp_res = self.client.post(
            f"/return-request/{req_id}/status",
            data={"status": "Dispatched", "courier_name": "Campus Courier", "tracking_reference": "TRK-9988"},
            follow_redirects=True,
        )
        self.assertIn(b"Dispatched", disp_res.data)

        self.client.get("/logout")
        self.client.post("/login", data={"email": "maya@student.edu", "password": "Password123"})
        deliv_res = self.client.post(
            f"/return-request/{req_id}/status",
            data={"status": "Delivered"},
            follow_redirects=True,
        )
        self.assertIn(b"Delivered", deliv_res.data)

        final_res = self.client.post(
            f"/return-request/{req_id}/status",
            data={"status": "Successfully Returned"},
            follow_redirects=True,
        )
        self.assertIn(b"Successfully Returned", final_res.data)

        # Check Dashboard shows Successfully Returned & EmailLog recorded lifecycle emails
        dash_res = self.client.get("/dashboard")
        self.assertIn(b"Successfully Returned", dash_res.data)

        with self.app.app_context():
            maya_emails = [e.subject for e in EmailLog.query.filter_by(recipient_email="maya@student.edu").all()]
            self.assertTrue(any("Possible Match Found" in s for s in maya_emails))
            self.assertTrue(any("Accepted Return Request" in s for s in maya_emails))
            self.assertTrue(any("Collection Appointment Confirmed" in s for s in maya_emails))
            self.assertTrue(any("Lost and Found Office" in s for s in maya_emails))
            self.assertTrue(any("Dispatched" in s for s in maya_emails))
            self.assertTrue(any("Delivered" in s for s in maya_emails))
            self.assertTrue(any("Successfully Returned" in s for s in maya_emails))
            sam = User.query.filter_by(email="sam@student.edu").first()
            self.assertEqual(sam.reward_points, 75)  # +25 found + 50 returned

    def test_finder_privacy_and_role_based_access(self):
        # 1. Person B (Finder) submits a found item WITHOUT sharing phone with owner
        self._register_and_login("Finder Priya", "priya.b@student.edu", phone="9000011111")
        self.client.post(
            "/report/found",
            data={
                "title": "Silver Laptop Charger",
                "category": "Electronics",
                "description": "Found MacBook USB-C charger in Lab 3",
                "event_date": date.today().isoformat(),
                "location_name": "Computer Lab 3",
                "latitude": "28.6155",
                "longitude": "77.2110",
                "finder_full_name": "Priya SecretFinder",
                "finder_email": "priya.private@refind.edu",
                "finder_phone": "+91-99887-76655",
                # share_phone_with_owner intentionally omitted (False)
                "return_option": "direct_collection",
                "safe_contact_method": "In-App Relay",
                "collection_location": "CS Block Reception",
                "collection_datetime": "2026-12-16 02:00 PM",
                "hidden_detail": "Small green tape wrapped near plug",
                "image": (make_test_image_bytes((200, 205, 210)), "charger.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        with self.app.app_context():
            found_id = Item.query.filter_by(report_type="found").first().id
        self.client.get("/logout")

        # 2. Anonymous visitor cannot see Finder details on /search, /item/<id>, or APIs
        for url in ["/search", f"/item/{found_id}", "/api/items", f"/api/items/{found_id}/matches"]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn(b"Priya SecretFinder", resp.data)
            self.assertNotIn(b"priya.private@refind.edu", resp.data)
            self.assertNotIn(b"+91-99887-76655", resp.data)

        # Unauthenticated finder-contact API redirects to login
        anon_api = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(anon_api.status_code, 302)

        # 3. Unrelated registered user (Stranger Bob) is blocked (403) & sees zero private details
        self._register_and_login("Stranger Bob", "bob.stranger@student.edu")
        bob_detail = self.client.get(f"/item/{found_id}")
        self.assertNotIn(b"Priya SecretFinder", bob_detail.data)
        self.assertNotIn(b"priya.private@refind.edu", bob_detail.data)
        self.assertNotIn(b"+91-99887-76655", bob_detail.data)
        bob_api = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(bob_api.status_code, 403)
        self.client.get("/logout")

        # 4. Person A (Owner Maya) submits lost report + Return Request -> STILL blocked before verification!
        self._register_and_login("Owner Maya", "maya.owner@student.edu")
        self.client.post(
            "/report/lost",
            data={
                "title": "Silver MacBook Charger",
                "category": "Electronics",
                "description": "Lost my laptop charger in Lab 3",
                "event_date": date.today().isoformat(),
                "location_name": "Computer Lab 3",
                "contact_info": "maya.owner@student.edu",
                "image": (make_test_image_bytes((198, 202, 208)), "my_charger.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.client.post(
            f"/item/{found_id}/return-request",
            data={
                "return_option": "direct_collection",
                "hidden_identifying_details": "Green electrical tape near plug",
            },
            follow_redirects=True,
        )
        # Before verification: Person A cannot see Finder details in page source, dashboard, or API
        pre_verify_detail = self.client.get(f"/item/{found_id}")
        self.assertNotIn(b"Priya SecretFinder", pre_verify_detail.data)
        self.assertNotIn(b"priya.private@refind.edu", pre_verify_detail.data)
        self.assertNotIn(b"+91-99887-76655", pre_verify_detail.data)
        pre_verify_api = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(pre_verify_api.status_code, 403)
        self.client.get("/logout")

        # 5. Admin verifies & approves return request; Admin sees COMPLETE finder details (including phone)
        with self.app.app_context():
            admin = User(full_name="Super Admin", email="admin@refind.edu", phone="000", is_admin=True)
            admin.set_password("AdminPass1")
            db.session.add(admin)
            db.session.commit()
            req_id = ReturnRequest.query.first().id

        self.client.post("/login", data={"email": "admin@refind.edu", "password": "AdminPass1"})
        adm_dash = self.client.get("/admin")
        self.assertIn(b"Priya SecretFinder", adm_dash.data)
        self.assertIn(b"priya.private@refind.edu", adm_dash.data)
        self.assertIn(b"+91-99887-76655", adm_dash.data)
        self.assertIn(b"maya.owner@student.edu", adm_dash.data)

        adm_api = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(adm_api.status_code, 200)
        self.assertEqual(adm_api.get_json()["finder_contact"]["phone"], "+91-99887-76655")

        self.client.post(
            f"/return-request/{req_id}/accept",
            data={
                "return_option": "direct_collection",
                "collection_location": "CS Block Reception",
                "collection_datetime": "2026-12-16 02:00 PM",
            },
            follow_redirects=True,
        )
        self.client.get("/logout")

        # 6. Now verified Owner Maya sees Finder name & email, but NOT phone (since share_phone_with_owner=False)
        self.client.post("/login", data={"email": "maya.owner@student.edu", "password": "Password123"})
        maya_api = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(maya_api.status_code, 200)
        fc_json = maya_api.get_json()["finder_contact"]
        self.assertEqual(fc_json["full_name"], "Priya SecretFinder")
        self.assertEqual(fc_json["email"], "priya.private@refind.edu")
        self.assertIsNone(fc_json["phone"])

        maya_dash = self.client.get("/dashboard")
        self.assertIn(b"Priya SecretFinder", maya_dash.data)
        self.assertIn(b"priya.private@refind.edu", maya_dash.data)
        self.assertIn(b"CS Block Reception", maya_dash.data)
        self.assertNotIn(b"+91-99887-76655", maya_dash.data)

    def test_mark_as_found_delete_and_resolved_history(self):
        # 1. Finder posts found headphones, Owner posts lost headphones -> match + return request created
        self._register_and_login("Finder Leo", "leo@student.edu")
        self.client.post(
            "/report/found",
            data={
                "title": "Black Over-Ear Headphones",
                "category": "Electronics",
                "description": "Found black wireless headphones in Auditorium",
                "event_date": date.today().isoformat(),
                "location_name": "Main Auditorium",
                "contact_info": "leo@student.edu",
                "image": (make_test_image_bytes((30, 30, 35)), "headphones_found.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        with self.app.app_context():
            found_id = Item.query.filter_by(report_type="found").first().id
            leo_id = User.query.filter_by(email="leo@student.edu").first().id
        self.client.get("/logout")

        self._register_and_login("Owner Nina", "nina@student.edu")
        self.client.post(
            "/report/lost",
            data={
                "title": "Black Over-Ear Wireless Headphones",
                "category": "Electronics",
                "description": "Lost black headphones in Main Auditorium",
                "event_date": date.today().isoformat(),
                "location_name": "Main Auditorium",
                "contact_info": "nina@student.edu",
                "image": (make_test_image_bytes((32, 32, 36)), "headphones_lost.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        with self.app.app_context():
            lost_id = Item.query.filter_by(report_type="lost").first().id

        self.client.post(
            f"/item/{found_id}/return-request",
            data={
                "lost_item_id": str(lost_id),
                "return_option": "direct_collection",
                "hidden_identifying_details": "Red sticker on left earcup",
            },
            follow_redirects=True,
        )
        self.client.get("/logout")

        # 2. Unauthorized user cannot Mark as Found or Delete someone else's report (403)
        self._register_and_login("Intruder Eve", "eve@student.edu")
        self.assertEqual(self.client.post(f"/item/{lost_id}/mark-found").status_code, 403)
        self.assertEqual(self.client.post(f"/item/{lost_id}/delete").status_code, 403)
        self.client.get("/logout")

        # 3. Owner Nina marks lost item as Found by Owner
        self.client.post("/login", data={"email": "nina@student.edu", "password": "Password123"})
        mf_res = self.client.post(f"/item/{lost_id}/mark-found", follow_redirects=True)
        self.assertEqual(mf_res.status_code, 200)
        self.assertIn(b"Found by Owner", mf_res.data)

        # Removed from active search & API & AI matching
        search_res = self.client.get("/search?q=Over-Ear+Wireless")
        self.assertNotIn(b"Black Over-Ear Wireless Headphones", search_res.data)
        api_items = self.client.get("/api/items?q=Over-Ear+Wireless").get_json()
        self.assertEqual(api_items["count"], 0)
        api_matches = self.client.get(f"/api/items/{lost_id}/matches").get_json()
        self.assertEqual(len(api_matches["matches"]), 0)

        # Dashboard shows it under Resolved Reports
        dash_res = self.client.get("/dashboard")
        self.assertIn(b"Resolved Reports (1)", dash_res.data)
        self.assertIn(b"Found by Owner", dash_res.data)

        with self.app.app_context():
            lost_item = db.session.get(Item, lost_id)
            self.assertEqual(lost_item.status, "Found by Owner")
            self.assertIsNotNone(lost_item.resolved_at)
            rr = ReturnRequest.query.first()
            self.assertEqual(rr.status, "Cancelled")
            leo_notifs = Notification.query.filter_by(user_id=leo_id).all()
            self.assertTrue(any("Found by Owner" in n.title for n in leo_notifs))
            leo_emails = EmailLog.query.filter_by(recipient_email="leo@student.edu").all()
            self.assertTrue(any("Found by Owner" in e.subject for e in leo_emails))

        # 4. Owner posts another lost item and deletes it -> soft-deleted, hidden from search, audit preserved
        self.client.post(
            "/report/lost",
            data={
                "title": "Blue Umbrella",
                "category": "Accessories & Eyewear",
                "description": "Left blue umbrella in bus",
                "event_date": date.today().isoformat(),
                "location_name": "Bus Stop",
                "contact_info": "nina@student.edu",
            },
            follow_redirects=True,
        )
        with self.app.app_context():
            umb_id = Item.query.filter_by(title="Blue Umbrella").first().id

        del_res = self.client.post(f"/item/{umb_id}/delete", follow_redirects=True)
        self.assertEqual(del_res.status_code, 200)
        self.assertNotIn(b"Blue Umbrella", self.client.get("/search?q=Umbrella").data)

        with self.app.app_context():
            umb = db.session.get(Item, umb_id)
            self.assertIsNotNone(umb)  # Preserved for audit history
            self.assertTrue(umb.is_deleted)
            self.assertEqual(umb.status, "Deleted by Owner")

    def test_contact_permission_and_approximate_location(self):
        # 1. Rahul (Found item owner) reports Found ID card with approximate & private exact location + private phone
        self._register_and_login("Rahul Finder", "rahul@college.edu", phone="+91-91234-56789")
        self.client.post(
            "/report/found",
            data={
                "title": "College Student ID Card",
                "category": "Documents & ID",
                "description": "Found a student ID card in blue lanyard",
                "event_date": date.today().isoformat(),
                "location_name": "Near Vaagdevi College, Warangal",
                "exact_location": "College Library, Second Floor",
                "hide_exact_location": "on",
                "latitude": "17.9891",
                "longitude": "79.5324",
                "finder_full_name": "Rahul Finder",
                "finder_email": "rahul@college.edu",
                "finder_phone": "+91-91234-56789",
                "return_option": "direct_collection",
                "safe_contact_method": "In-App Relay",
                "image": (make_test_image_bytes((35, 95, 220)), "idcard.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        with self.app.app_context():
            found_id = Item.query.filter_by(report_type="found").first().id
            rahul_id = User.query.filter_by(email="rahul@college.edu").first().id
        self.client.get("/logout")

        # 2. Public endpoints show ONLY approximate location; never phone, exact location, or exact GPS
        for url in ["/search", f"/item/{found_id}", "/api/items", f"/api/items/{found_id}/matches"]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Near Vaagdevi College, Warangal", resp.data)
            self.assertNotIn(b"College Library, Second Floor", resp.data)
            self.assertNotIn(b"17.9891", resp.data)
            self.assertNotIn(b"79.5324", resp.data)
            self.assertNotIn(b"+91-91234-56789", resp.data)

        # 3. Ruchitha (Lost item owner) requests contact permission
        self._register_and_login("Ruchitha Owner", "ruchitha@college.edu", phone="+91-90000-22222")
        cr_res = self.client.post(
            f"/item/{found_id}/contact-request",
            data={"message": "I lost my ID card near the library!"},
            follow_redirects=True,
        )
        self.assertEqual(cr_res.status_code, 200)
        self.assertIn(b"Pending", cr_res.data)
        self.assertNotIn(b"+91-91234-56789", cr_res.data)
        self.assertNotIn(b"College Library, Second Floor", cr_res.data)
        self.assertEqual(self.client.get(f"/api/items/{found_id}/finder-contact").status_code, 403)

        # Prevent duplicate request
        dup_res = self.client.post(
            f"/item/{found_id}/contact-request",
            data={"message": "Duplicate attempt"},
            follow_redirects=True,
        )
        self.assertIn(b"already submitted a contact request", dup_res.data)
        with self.app.app_context():
            self.assertEqual(ContactRequest.query.count(), 1)
            req_id = ContactRequest.query.first().id
            ruchitha_id = User.query.filter_by(email="ruchitha@college.edu").first().id
            rahul_notifs = Notification.query.filter_by(user_id=rahul_id).all()
            self.assertTrue(any("Contact Permission Request" in n.title for n in rahul_notifs))

        # Ruchitha cannot accept/reject her own request (403)
        self.assertEqual(
            self.client.post(f"/contact-request/{req_id}/respond", data={"decision": "Accepted"}).status_code,
            403,
        )
        self.client.get("/logout")

        # 4. Another user (Stranger Sam) also requests -> Rahul REJECTS Sam
        self._register_and_login("Stranger Sam", "sam.other@college.edu")
        self.client.post(f"/item/{found_id}/contact-request", data={"message": "Is this mine?"})
        with self.app.app_context():
            sam_req_id = ContactRequest.query.filter(ContactRequest.id != req_id).first().id
            sam_id = User.query.filter_by(email="sam.other@college.edu").first().id
        self.client.get("/logout")

        # 5. Rahul logs in -> Rejects Sam, Accepts Ruchitha
        self.client.post("/login", data={"email": "rahul@college.edu", "password": "Password123"})
        rej_res = self.client.post(
            f"/contact-request/{sam_req_id}/respond",
            data={"decision": "Rejected"},
            follow_redirects=True,
        )
        self.assertEqual(rej_res.status_code, 200)
        self.assertIn(b"Rejected", rej_res.data)

        acc_res = self.client.post(
            f"/contact-request/{req_id}/respond",
            data={"decision": "Accepted"},
            follow_redirects=True,
        )
        self.assertEqual(acc_res.status_code, 200)
        self.assertIn(b"Accepted", acc_res.data)
        self.client.get("/logout")

        # 6. Rejected Sam STILL blocked from phone & exact location (403)
        self.client.post("/login", data={"email": "sam.other@college.edu", "password": "Password123"})
        sam_dash = self.client.get("/dashboard")
        self.assertIn(b"Rejected", sam_dash.data)
        self.assertNotIn(b"+91-91234-56789", sam_dash.data)
        self.assertNotIn(b"College Library, Second Floor", sam_dash.data)
        self.assertEqual(self.client.get(f"/api/items/{found_id}/finder-contact").status_code, 403)
        with self.app.app_context():
            sam_notifs = Notification.query.filter_by(user_id=sam_id).all()
            self.assertTrue(any("Rejected" in n.title for n in sam_notifs))
        self.client.get("/logout")

        # 7. Accepted Ruchitha securely views Rahul's phone number & exact location + received notification
        self.client.post("/login", data={"email": "ruchitha@college.edu", "password": "Password123"})
        ruchitha_dash = self.client.get("/dashboard")
        self.assertIn(b"Accepted", ruchitha_dash.data)
        self.assertIn(b"+91-91234-56789", ruchitha_dash.data)
        self.assertIn(b"College Library, Second Floor", ruchitha_dash.data)

        api_fc = self.client.get(f"/api/items/{found_id}/finder-contact")
        self.assertEqual(api_fc.status_code, 200)
        fc_data = api_fc.get_json()["finder_contact"]
        self.assertEqual(fc_data["phone"], "+91-91234-56789")
        self.assertEqual(fc_data["exact_location"], "College Library, Second Floor")

        with self.app.app_context():
            ruchitha_notifs = Notification.query.filter_by(user_id=ruchitha_id).all()
            self.assertTrue(any("Accepted" in n.title for n in ruchitha_notifs))

    def test_qr_code_lost_and_found_complete_workflow(self):
        # 1. Owner registers & reports a Lost College ID Card -> QR automatically generated
        self._register_and_login("Kavya Owner", "kavya.qr@college.edu", phone="+91-88888-11111")
        res = self.client.post(
            "/report/lost",
            data={
                "title": "Lost College ID Card - CSE Dept",
                "category": "Documents & ID",
                "description": "Blue lanyard ID card lost near Hostel Block C",
                "event_date": date.today().isoformat(),
                "location_name": "Near Hostel Block C",
                "contact_info": "kavya.qr@college.edu | +91-88888-11111",
                "hidden_detail": "Roll No 23CSE042 written on back",
                "image": (make_test_image_bytes((40, 80, 210)), "college_id.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)

        with self.app.app_context():
            item = Item.query.filter_by(title="Lost College ID Card - CSE Dept").first()
            qr_rec = ItemQRCode.query.filter_by(item_id=item.id).first()
            self.assertIsNotNone(qr_rec)
            self.assertGreaterEqual(len(qr_rec.qr_token), 20)
            self.assertNotEqual(qr_rec.qr_token, str(item.id))
            token = qr_rec.qr_token
            item_id = item.id
            qr_id = qr_rec.id
            kavya_id = item.user_id

        # 2. Download QR Code as PNG and SVG + API generate/details
        png_res = self.client.get(f"/qr/{token}/image.png?download=1")
        self.assertEqual(png_res.status_code, 200)
        self.assertIn("image/png", png_res.content_type)
        self.assertTrue(png_res.data.startswith(b"\x89PNG"))

        svg_res = self.client.get(f"/qr/{token}/image.svg?download=1")
        self.assertEqual(svg_res.status_code, 200)
        self.assertIn("image/svg+xml", svg_res.content_type)
        self.assertIn(b"<svg", svg_res.data)

        api_gen = self.client.post(f"/api/qr/generate/{item_id}")
        self.assertEqual(api_gen.status_code, 200)
        self.assertEqual(api_gen.get_json()["qr_token"], token)

        self.client.get("/logout")

        # 3. Anonymous camera scan opens safe public QR page without leaking phone/email/hidden_detail
        anon_scan = self.client.get(f"/qr/{token}")
        self.assertEqual(anon_scan.status_code, 200)
        self.assertIn(b"Lost College ID Card - CSE Dept", anon_scan.data)
        self.assertIn(b"Near Hostel Block C", anon_scan.data)
        self.assertNotIn(b"+91-88888-11111", anon_scan.data)
        self.assertNotIn(b"kavya.qr@college.edu", anon_scan.data)
        self.assertNotIn(b"23CSE042", anon_scan.data)

        api_qr = self.client.get(f"/api/qr/{token}")
        self.assertEqual(api_qr.status_code, 200)
        self.assertNotIn(b"+91-88888-11111", api_qr.data)
        self.assertNotIn(b"kavya.qr@college.edu", api_qr.data)

        # 4. Finder logs in, scans QR, clicks "I Found This Item", sends message & requests contact permission
        self._register_and_login("Arjun Finder", "arjun.finder@college.edu", phone="+91-77777-33333")
        found_alert = self.client.post(
            f"/qr/{token}/found-alert",
            data={"note": "Found your ID card near Hostel C steps!"},
            follow_redirects=True,
        )
        self.assertEqual(found_alert.status_code, 200)
        self.assertIn(b"Found your ID card near Hostel C steps!", found_alert.data)
        self.assertNotIn(b"+91-88888-11111", found_alert.data)

        # Request Contact Permission while logged in as Finder
        cr_res = self.client.post(
            f"/item/{item_id}/contact-request",
            data={"message": "Can I call you to hand over your ID card?"},
            follow_redirects=True,
        )
        self.assertEqual(cr_res.status_code, 200)
        self.assertEqual(self.client.get(f"/api/items/{item_id}/finder-contact").status_code, 403)
        self.client.get("/logout")

        # 5. Another user requests contact permission -> Kavya rejects them, accepts Arjun, and replies privately
        self._register_and_login("Other User", "other.qr@college.edu")
        self.client.post(f"/item/{item_id}/contact-request", data={"message": "Test"})
        self.client.get("/logout")

        self.client.post("/login", data={"email": "kavya.qr@college.edu", "password": "Password123"})
        kavya_dash = self.client.get("/dashboard")
        self.assertIn(b"Found your ID card near Hostel C steps!", kavya_dash.data)

        # Reply privately to Arjun
        with self.app.app_context():
            arjun = User.query.filter_by(email="arjun.finder@college.edu").first()
            arjun_req = ContactRequest.query.filter_by(found_item_id=item_id, requester_id=arjun.id).first()
            other = User.query.filter_by(email="other.qr@college.edu").first()
            other_req = ContactRequest.query.filter_by(found_item_id=item_id, requester_id=other.id).first()
            arjun_id, arjun_req_id, other_req_id = arjun.id, arjun_req.id, other_req.id

        self.client.post(
            f"/item/{item_id}/message",
            data={"recipient_id": str(arjun_id), "body": "Thank you Arjun! Please meet at Main Gate."},
            follow_redirects=True,
        )
        self.client.post(f"/contact-request/{other_req_id}/respond", data={"decision": "Rejected"})
        self.client.post(f"/contact-request/{arjun_req_id}/respond", data={"decision": "Accepted"})
        self.client.get("/logout")

        # Rejected Other User still cannot see phone
        self.client.post("/login", data={"email": "other.qr@college.edu", "password": "Password123"})
        self.assertEqual(self.client.get(f"/api/items/{item_id}/finder-contact").status_code, 403)
        self.assertNotIn(b"+91-88888-11111", self.client.get(f"/qr/{token}").data)
        self.client.get("/logout")

        # Accepted Arjun can see Kavya's phone & reply message
        self.client.post("/login", data={"email": "arjun.finder@college.edu", "password": "Password123"})
        arjun_qr = self.client.get(f"/qr/{token}")
        self.assertIn(b"+91-88888-11111", arjun_qr.data)
        self.assertIn(b"Thank you Arjun! Please meet at Main Gate.", arjun_qr.data)
        self.client.get("/logout")

        # 6. Admin QR Management: rapid scans flag suspicious, Admin disables QR -> 403 on scan & API
        with self.app.app_context():
            admin = User(full_name="QR Admin", email="qradmin@refind.edu", phone="000", is_admin=True)
            admin.set_password("AdminPass1")
            db.session.add(admin)
            db.session.commit()

        for _ in range(9):
            self.client.get(f"/qr/{token}")
        with self.app.app_context():
            qr_check = db.session.get(ItemQRCode, qr_id)
            self.assertTrue(qr_check.is_suspicious)
            self.assertGreaterEqual(QRScanLog.query.filter_by(qr_id=qr_id).count(), 10)

        self.client.post("/login", data={"email": "qradmin@refind.edu", "password": "AdminPass1"})
        adm_res = self.client.get("/admin")
        self.assertIn(b"QR Codes &amp; Scans", adm_res.data)
        self.assertIn(b"Suspicious Activity", adm_res.data)

        tog_res = self.client.post(f"/admin/qr/{qr_id}/toggle", follow_redirects=True)
        self.assertIn(b"Disabled", tog_res.data)

        # Disabled QR blocks scanning and API
        self.assertEqual(self.client.get(f"/qr/{token}").status_code, 403)
        self.assertEqual(self.client.get(f"/api/qr/{token}").status_code, 403)

    def test_google_maps_location_picker_api_and_500m_matching(self):
        # Register Ruchitha (lost owner) and Rahul (finder)
        self.client.post(
            "/register",
            data={
                "full_name": "Ruchitha Loc",
                "email": "ruchitha.loc@college.edu",
                "phone": "+91-90001-10001",
                "password": "Password123",
                "confirm_password": "Password123",
            },
        )
        self.client.get("/logout")
        self.client.post(
            "/register",
            data={
                "full_name": "Rahul Loc",
                "email": "rahul.loc@college.edu",
                "phone": "+91-90002-20002",
                "password": "Password123",
                "confirm_password": "Password123",
            },
        )
        self.client.get("/logout")

        # 1. Unauthenticated access to location search/reverse/report is blocked (redirected to login)
        self.assertEqual(self.client.get("/api/locations/search?q=Library").status_code, 302)
        self.assertEqual(self.client.post("/report/lost", data={"title": "Test"}).status_code, 302)

        # 2. Log in as Ruchitha and verify picker UI + geocoding API + coordinate validation
        self.client.post("/login", data={"email": "ruchitha.loc@college.edu", "password": "Password123"})
        from unittest.mock import patch

        lost_page = self.client.get("/report/lost")
        self.assertEqual(lost_page.status_code, 200)
        self.assertIn(b"locationSearchInput", lost_page.data)
        self.assertIn(b"loadNearbyPlacesBtn", lost_page.data)
        self.assertIn(b"Use My Current Location", lost_page.data)
        self.assertIn(b"Confirm Location", lost_page.data)
        self.assertIn(b"Clear Location", lost_page.data)
        # Ensure hardcoded campus quick-preset chips are removed
        self.assertNotIn(b"data-preset-loc", lost_page.data)

        # Offline / failed geocoding returns empty results + honest error (never fake preset coords)
        with patch("services.geocoder._http_get_json", side_effect=OSError("offline")):
            offline_search = self.client.get("/api/locations/search?q=SomeUnknownCampusPlace999")
            self.assertEqual(offline_search.status_code, 200)
            offline_data = offline_search.get_json()
            self.assertEqual(offline_data["results"], [])
            self.assertIsNotNone(offline_data["error"])

        # Mocked worldwide Nominatim geocoding + reverse + Overpass nearby POIs
        mock_nominatim = [
            {
                "lat": "18.026940",
                "lon": "79.553032",
                "name": "Kakatiya University",
                "display_name": "Kakatiya University, Hanamkonda, Warangal, Telangana, 506009, India",
                "type": "university",
                "address": {"university": "Kakatiya University", "city": "Warangal"},
            }
        ]
        with patch("services.geocoder._http_get_json", return_value=mock_nominatim):
            search_res = self.client.get("/api/locations/search?q=Kakatiya University")
            self.assertEqual(search_res.status_code, 200)
            res_json = search_res.get_json()
            self.assertEqual(res_json["results"][0]["label"], "Kakatiya University, Warangal")
            self.assertAlmostEqual(res_json["results"][0]["lat"], 18.02694, places=4)

        mock_rev = {
            "display_name": "Eiffel Tower, Avenue Anatole France, Paris, France",
            "address": {"building": "Eiffel Tower", "city": "Paris"},
        }
        with patch("services.geocoder._http_get_json", return_value=mock_rev):
            rev_ok = self.client.get("/api/locations/reverse?lat=48.858260&lng=2.294501")
            self.assertEqual(rev_ok.status_code, 200)
            self.assertIn("Paris", rev_ok.get_json()["address"])

        mock_overpass = {
            "elements": [
                {
                    "type": "node",
                    "id": 101,
                    "lat": 18.0275,
                    "lon": 79.5538,
                    "tags": {"name": "University Engineering Block", "amenity": "college"},
                },
                {
                    "type": "node",
                    "id": 102,
                    "lat": 18.0241,
                    "lon": 79.5512,
                    "tags": {"name": "KU Bus Stop", "highway": "bus_stop"},
                },
            ]
        }
        with patch("services.geocoder._http_post_json", return_value=mock_overpass):
            nearby_res = self.client.get("/api/locations/nearby?lat=18.026940&lng=79.553032&radius=1500")
            self.assertEqual(nearby_res.status_code, 200)
            places = nearby_res.get_json()["places"]
            self.assertEqual(len(places), 2)
            self.assertEqual({p["category"] for p in places}, {"college", "bus"})

        rev_bad = self.client.get("/api/locations/reverse?lat=125.0&lng=79.599939")
        self.assertEqual(rev_bad.status_code, 400)

        # Invalid coordinate form submission should not save
        bad_report = self.client.post(
            "/report/lost",
            data={
                "title": "Bad Coord ID Card",
                "category": "ID Cards & Documents",
                "description": "Blue ID card",
                "event_date": date.today().isoformat(),
                "location_name": "Nowhere",
                "latitude": "99.5",
                "longitude": "79.5",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Latitude must be between -90 and 90", bad_report.data)

        # Valid lost report at Kakatiya University (with uploaded image & full address)
        self.client.post(
            "/report/lost",
            data={
                "title": "College Student ID Card",
                "category": "ID Cards & Documents",
                "description": "University ID card with blue lanyard",
                "image": (make_test_image_bytes((30, 90, 200)), "id_card.jpg"),
                "event_date": date.today().isoformat(),
                "location_name": "Kakatiya University, Warangal",
                "location_address": "Kakatiya University, Hanamkonda, Warangal, Telangana, 506009, India",
                "latitude": "18.026940",
                "longitude": "79.553032",
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        with self.app.app_context():
            lost_item = Item.query.filter_by(title="College Student ID Card").first()
            self.assertIsNotNone(lost_item)
            self.assertAlmostEqual(lost_item.latitude, 18.02694, places=4)
            self.assertAlmostEqual(lost_item.longitude, 79.553032, places=4)
            self.assertIn("506009", lost_item.location_address)
            lost_id = lost_item.id

        # Refresh, detail, search, and /api/locations/lost persistence checks
        lost_detail = self.client.get(f"/item/{lost_id}")
        self.assertIn(b"View Location on Map", lost_detail.data)
        self.assertIn(b"506009", lost_detail.data)
        search_lost = self.client.get("/search?q=College Student ID Card")
        self.assertIn(b"18.02694", search_lost.data)
        self.assertIn(b"79.553032", search_lost.data)
        lost_api = self.client.get("/api/locations/lost").get_json()["items"]
        self.assertTrue(any(it["id"] == lost_id for it in lost_api))
        self.client.get("/logout")

        # 3. Rahul reports found item ~160m away (within 500m threshold) + an unrelated item at same coords
        self.client.post("/login", data={"email": "rahul.loc@college.edu", "password": "Password123"})
        self.client.post(
            "/report/found",
            data={
                "title": "Student ID Card Blue Strap",
                "category": "ID Cards & Documents",
                "description": "Found ID card on reading bench",
                "event_date": date.today().isoformat(),
                "location_name": "Near KU Main Gate, Hanamkonda",
                "location_address": "KU Road, Hanamkonda, Warangal, Telangana, India",
                "exact_location": "KU Security Cabin Locker 12",
                "hide_exact_location": "on",
                "latitude": "18.028100",
                "longitude": "79.553900",
                "finder_phone": "+91-90002-20002",
                "return_option": "college_office",
                "collection_location": "KU Security Desk",
            },
            follow_redirects=True,
        )
        # Unrelated found item at identical coordinates must NOT match by location alone
        self.client.post(
            "/report/found",
            data={
                "title": "Green Umbrella Broken Handle",
                "category": "Umbrellas & Rainwear",
                "description": "Found green rain umbrella",
                "event_date": (date.today() - timedelta(days=20)).isoformat(),
                "location_name": "Near KU Gate",
                "hide_exact_location": "on",
                "latitude": "18.026940",
                "longitude": "79.553032",
            },
            follow_redirects=True,
        )
        with self.app.app_context():
            found_item = Item.query.filter_by(title="Student ID Card Blue Strap").first()
            unrelated_item = Item.query.filter_by(title="Green Umbrella Broken Handle").first()
            self.assertIsNotNone(found_item)
            self.assertAlmostEqual(found_item.latitude, 18.0281, places=4)
            found_id = found_item.id
            unrelated_id = unrelated_item.id

            ruchitha = User.query.filter_by(email="ruchitha.loc@college.edu").first()
            notifs = Notification.query.filter_by(user_id=ruchitha.id, category="match").all()
            self.assertTrue(any("Student ID Card Blue Strap" in n.title or "m away" in n.message for n in notifs))
            self.assertFalse(any("Green Umbrella" in n.message or "Green Umbrella" in n.title for n in notifs))

        # Compare API proves similar item matches & unrelated item at 0m does not match on location alone
        cmp_ok = self.client.get(f"/api/locations/compare?lost_id={lost_id}&found_id={found_id}").get_json()
        self.assertTrue(cmp_ok["possible_match"])
        self.assertTrue(cmp_ok["within_nearby_threshold"])
        self.assertFalse(cmp_ok["location_sufficient_alone"])
        cmp_unrel = self.client.get(f"/api/locations/compare?lost_id={lost_id}&found_id={unrelated_id}").get_json()
        self.assertFalse(cmp_unrel["possible_match"])

        # /api/locations/found hides exact coordinates when hide_exact_location=True
        found_api = self.client.get("/api/locations/found").get_json()["items"]
        f_entry = next(it for it in found_api if it["id"] == found_id)
        self.assertTrue(f_entry["approximate"])
        self.assertIsNone(f_entry["location_address"])

        unauth_loc = self.client.post(
            f"/api/items/{lost_id}/location",
            json={"latitude": 18.05, "longitude": 79.58, "location_name": "Tampered"},
        )
        self.assertEqual(unauth_loc.status_code, 403)
        self.client.get("/logout")

        # 4. Ruchitha views Rahul's found item: sees View Location on Map & nearby badge, but NOT private phone/exact location
        self.client.post("/login", data={"email": "ruchitha.loc@college.edu", "password": "Password123"})
        found_detail = self.client.get(f"/item/{found_id}")
        self.assertEqual(found_detail.status_code, 200)
        self.assertIn(b"View Location on Map", found_detail.data)
        self.assertIn(b"Near KU Main Gate, Hanamkonda", found_detail.data)
        self.assertIn(b"Nearby (&le; 500m)", found_detail.data)
        self.assertNotIn(b"+91-90002-20002", found_detail.data)
        self.assertNotIn(b"KU Security Cabin Locker 12", found_detail.data)
        self.assertNotIn(b"18.0281", found_detail.data)

        # Ruchitha updates her own report location via API (200) & invalid check (400)
        self.assertEqual(
            self.client.post(f"/api/items/{lost_id}/location", json={"latitude": 200, "longitude": 79}).status_code,
            400,
        )
        ok_loc = self.client.post(
            f"/api/items/{lost_id}/location",
            json={
                "latitude": 18.0271,
                "longitude": 79.5532,
                "location_name": "Updated Library Steps, KU",
                "location_address": "Central Library, Kakatiya University, Warangal",
            },
        )
        self.assertEqual(ok_loc.status_code, 200)
        self.assertIn(b"Updated Library Steps, KU", self.client.get(f"/item/{lost_id}").data)


if __name__ == "__main__":
    unittest.main()
