import json
import os
import secrets
from datetime import date, timedelta

from PIL import Image, ImageDraw, ImageFont

from models import Claim, EmailLog, Item, ItemQRCode, Match, Notification, ReturnRequest, SecureMessage, User, db
from services.ai_matcher import classify_item_image, compute_match_scores


def _draw_sample_photo(filename: str, bg_color, accent_color, shape_type: str, label: str, upload_dir: str):
    path = os.path.join(upload_dir, filename)
    if os.path.exists(path):
        return path

    img = Image.new("RGB", (640, 480), bg_color)
    draw = ImageDraw.Draw(img)

    # Subtle studio backdrop gradient bands
    for y in range(480):
        shade = int(12 * (y / 480))
        r = max(0, min(255, bg_color[0] - shade))
        g = max(0, min(255, bg_color[1] - shade))
        b = max(0, min(255, bg_color[2] - shade))
        draw.line([(0, y), (640, y)], fill=(r, g, b))

    # Draw recognizable stylized item illustration
    if shape_type == "backpack":
        draw.rounded_rectangle([200, 110, 440, 390], radius=45, fill=accent_color, outline=(25, 35, 55), width=6)
        draw.arc([265, 65, 375, 140], start=180, end=360, fill=(25, 35, 55), width=10)
        draw.rounded_rectangle([235, 240, 405, 355], radius=22, fill=(30, 58, 138), outline=(219, 234, 254), width=3)
        draw.line([(235, 275), (405, 275)], fill=(219, 234, 254), width=4)
    elif shape_type == "wallet":
        draw.rounded_rectangle([150, 145, 490, 345], radius=24, fill=accent_color, outline=(30, 20, 15), width=5)
        draw.line([(165, 175), (475, 175)], fill=(180, 130, 90), width=3)
        draw.rounded_rectangle([350, 220, 495, 270], radius=10, fill=(90, 55, 35), outline=(215, 180, 140), width=3)
        draw.ellipse([365, 235, 385, 255], fill=(235, 195, 95))
    elif shape_type == "phone":
        draw.rounded_rectangle([235, 75, 405, 405], radius=28, fill=(24, 24, 32), outline=accent_color, width=6)
        draw.rounded_rectangle([248, 95, 392, 382], radius=16, fill=(45, 75, 135))
        draw.rounded_rectangle([295, 84, 345, 92], radius=4, fill=(80, 80, 95))
        draw.ellipse([308, 387, 332, 397], fill=(100, 110, 130))
    elif shape_type == "keys":
        draw.ellipse([210, 130, 310, 230], outline=accent_color, width=14)
        draw.rounded_rectangle([280, 205, 450, 245], radius=12, fill=(212, 165, 55), outline=(120, 85, 20), width=3)
        draw.rectangle([340, 245, 365, 275], fill=(212, 165, 55))
        draw.rectangle([390, 245, 415, 285], fill=(212, 165, 55))
        draw.rounded_rectangle([185, 220, 260, 340], radius=18, fill=(30, 41, 59), outline=(148, 163, 184), width=3)
    elif shape_type == "earbuds":
        draw.rounded_rectangle([225, 140, 415, 340], radius=55, fill=accent_color, outline=(203, 213, 225), width=5)
        draw.line([(225, 215), (415, 215)], fill=(148, 163, 184), width=4)
        draw.ellipse([312, 245, 328, 261], fill=(34, 197, 94))
    elif shape_type == "watch":
        draw.rectangle([285, 70, 355, 410], fill=(40, 45, 55))
        draw.rounded_rectangle([245, 160, 395, 320], radius=34, fill=accent_color, outline=(180, 190, 205), width=6)
        draw.rounded_rectangle([262, 178, 378, 302], radius=22, fill=(15, 23, 42))
        draw.arc([285, 205, 355, 275], start=0, end=270, fill=(56, 189, 248), width=6)
    else:
        draw.rounded_rectangle([200, 120, 440, 360], radius=30, fill=accent_color, outline=(30, 41, 59), width=5)

    # Subtle bottom tag bar
    draw.rectangle([0, 430, 640, 480], fill=(15, 23, 42))
    font = ImageFont.load_default()
    draw.text((24, 448), f"ReFind Sample Photo • {label}", fill=(226, 232, 240), font=font)
    img.save(path, format="JPEG", quality=90)
    return path


def seed_demo_data(upload_dir: str) -> None:
    """Populate initial demo data once when the database is empty."""
    if User.query.first() is not None:
        return

    os.makedirs(upload_dir, exist_ok=True)

    # 1. Users (1 admin + 3 regular users)
    admin = User(
        full_name="Campus Admin",
        email="admin@refind.edu",
        phone="+91 98765 00001",
        is_admin=True,
        reward_points=40,
    )
    admin.set_password("Admin@123")

    aarav = User(
        full_name="Aarav Sharma",
        email="aarav@student.edu",
        phone="+91 98765 11223",
        is_admin=False,
        reward_points=65,
    )
    aarav.set_password("Student@123")

    priya = User(
        full_name="Priya Nair",
        email="priya@student.edu",
        phone="+91 98765 44556",
        is_admin=False,
        reward_points=125,
    )
    priya.set_password("Student@123")

    rohan = User(
        full_name="Rohan Verma",
        email="rohan@student.edu",
        phone="+91 98765 77889",
        is_admin=False,
        reward_points=85,
    )
    rohan.set_password("Student@123")

    db.session.add_all([admin, aarav, priya, rohan])
    db.session.flush()

    today = date.today()

    # 2. Sample images
    specs = [
        ("seed_backpack_lost.jpg", (236, 242, 250), (37, 99, 235), "backpack", "Cobalt Backpack"),
        ("seed_backpack_found.jpg", (228, 236, 248), (30, 90, 220), "backpack", "Found Blue Bag"),
        ("seed_wallet_lost.jpg", (245, 240, 235), (110, 62, 34), "wallet", "Brown Leather Wallet"),
        ("seed_wallet_found.jpg", (242, 237, 232), (105, 58, 30), "wallet", "Found Leather Wallet"),
        ("seed_phone_lost.jpg", (235, 240, 246), (148, 163, 184), "phone", "Space Gray Smartphone"),
        ("seed_keys_found.jpg", (244, 244, 240), (180, 140, 40), "keys", "Brass Keys & Fob"),
        ("seed_earbuds_lost.jpg", (238, 242, 246), (248, 250, 252), "earbuds", "White Wireless Earbuds"),
        ("seed_watch_found.jpg", (232, 238, 245), (51, 65, 85), "watch", "Dark Smart Watch"),
    ]
    for fname, bg, acc, shp, lbl in specs:
        _draw_sample_photo(fname, bg, acc, shp, lbl, upload_dir)

    sample_items = [
        {
            "user_id": aarav.id,
            "report_type": "lost",
            "title": "Cobalt Blue Laptop Backpack",
            "category": "Bags & Backpacks",
            "description": "Blue waterproof college backpack with silver zipper and front pocket containing a Physics notebook.",
            "image_filename": "seed_backpack_lost.jpg",
            "event_date": today - timedelta(days=2),
            "location_name": "Vaagdevi College Central Library, Bollikunta",
            "latitude": 17.890211,
            "longitude": 79.599939,
            "contact_info": "aarav@student.edu",
            "safe_contact_method": "In-App Relay",
            "return_option": "college_office",
            "hidden_detail": "Inside front pocket: Physics 101 notebook with name Aarav Sharma and a NASA pin on strap.",
            "status": "Possible Match Found",
        },
        {
            "user_id": priya.id,
            "report_type": "found",
            "title": "Blue Waterproof Backpack near Reading Hall",
            "category": "Bags & Backpacks",
            "description": "Found a blue college backpack left under Table 14 in the Vaagdevi Library reading hall.",
            "image_filename": "seed_backpack_found.jpg",
            "event_date": today - timedelta(days=1),
            "location_name": "Near Vaagdevi College Campus, Bollikunta, Warangal",
            "exact_location": "Vaagdevi Library Reading Room, Table 14 (2nd Floor)",
            "latitude": 17.890550,
            "longitude": 79.600320,
            "contact_info": "Library Security Desk",
            "safe_contact_method": "College Lost and Found Office",
            "finder_full_name": priya.full_name,
            "finder_email": priya.email,
            "finder_phone": priya.phone,
            "share_phone_with_owner": True,
            "return_option": "college_office",
            "collection_location": "Vaagdevi Campus Security & Lost and Found Office, Block A",
            "collection_datetime": (today + timedelta(days=1)).strftime("%Y-%m-%d 10:00 AM - 05:00 PM"),
            "return_instructions": "Bring your Student ID card and describe the inner notebook to collect.",
            "hidden_detail": "Contains a blue spiral Physics 101 notebook and NASA pin on the upper strap.",
            "status": "Return Requested",
        },
        {
            "user_id": rohan.id,
            "report_type": "lost",
            "title": "Brown Bi-fold Leather Wallet",
            "category": "Wallet & Cards",
            "description": "Classic brown leather wallet with student bus pass and college ID inside.",
            "image_filename": "seed_wallet_lost.jpg",
            "event_date": today - timedelta(days=3),
            "location_name": "Bollikunta X Roads, Warangal",
            "latitude": 17.891411,
            "longitude": 79.615426,
            "contact_info": "rohan@student.edu",
            "safe_contact_method": "In-App Relay",
            "return_option": "direct_collection",
            "status": "Possible Match Found",
        },
        {
            "user_id": priya.id,
            "report_type": "found",
            "title": "Tan/Brown Leather Wallet with Bus Pass",
            "category": "Wallet & Cards",
            "description": "Picked up a brown leather wallet near the Bollikunta bus stop shelter.",
            "image_filename": "seed_wallet_found.jpg",
            "event_date": today - timedelta(days=2),
            "location_name": "Near Bollikunta Area, Warangal",
            "exact_location": "Bollikunta X Roads Bus Shelter East Corner",
            "latitude": 17.891750,
            "longitude": 79.615800,
            "contact_info": "Campus Gate Desk",
            "safe_contact_method": "In-App Relay",
            "finder_full_name": priya.full_name,
            "finder_email": priya.email,
            "finder_phone": priya.phone,
            "share_phone_with_owner": False,
            "return_option": "direct_collection",
            "collection_location": "Vaagdevi Main Gate Security Reception",
            "collection_datetime": (today + timedelta(days=1)).strftime("%Y-%m-%d 04:30 PM"),
            "return_instructions": "Meet at Main Gate Security Reception after verifying card name.",
            "status": "Possible Match Found",
        },
        {
            "user_id": aarav.id,
            "report_type": "lost",
            "title": "Midnight Black Smartphone in Gray Case",
            "category": "Electronics",
            "description": "Black smartphone with matte gray bumper case and small sticker on the back.",
            "image_filename": "seed_phone_lost.jpg",
            "event_date": today - timedelta(days=1),
            "location_name": "Vaagdevi Campus Canteen, Bollikunta",
            "latitude": 17.889950,
            "longitude": 79.599600,
            "contact_info": "+91 98765 11223",
            "safe_contact_method": "In-App Relay",
            "status": "Lost Report Submitted",
        },
        {
            "user_id": rohan.id,
            "report_type": "found",
            "title": "Brass House Keys with Black Key Fob",
            "category": "Keys",
            "description": "Set of two brass keys attached to a dark rectangular electronic fob.",
            "image_filename": "seed_keys_found.jpg",
            "event_date": today - timedelta(days=1),
            "location_name": "Near Vaagdevi Main Auditorium, Bollikunta",
            "exact_location": "Vaagdevi Auditorium East Parking Lot, Row B",
            "latitude": 17.889700,
            "longitude": 79.600400,
            "contact_info": "Main Gate Guard Room",
            "safe_contact_method": "In-App Relay",
            "finder_full_name": rohan.full_name,
            "finder_email": rohan.email,
            "finder_phone": rohan.phone,
            "share_phone_with_owner": False,
            "return_option": "delivery_courier",
            "collection_location": "Available for manual local courier / pickup coordination",
            "return_instructions": "Confirm key fob serial mark via ReFind messaging to arrange courier.",
            "status": "Found Report Submitted",
        },
        {
            "user_id": priya.id,
            "report_type": "lost",
            "title": "White Wireless Earbuds Charging Case",
            "category": "Electronics",
            "description": "Compact white wireless earbuds case with green LED indicator on front.",
            "image_filename": "seed_earbuds_lost.jpg",
            "event_date": today - timedelta(days=4),
            "location_name": "Warangal Railway Station Gate",
            "latitude": 17.968900,
            "longitude": 79.594100,
            "contact_info": "priya@student.edu",
            "safe_contact_method": "In-App Relay",
            "status": "Lost Report Submitted",
        },
        {
            "user_id": aarav.id,
            "report_type": "found",
            "title": "Dark Slate Fitness Smart Watch",
            "category": "Jewelry & Watches",
            "description": "Black silicone strap smartwatch found on bench near campus ground.",
            "image_filename": "seed_watch_found.jpg",
            "event_date": today,
            "location_name": "Near Hanamkonda Bus Stand, Warangal",
            "exact_location": "Hanamkonda Bus Stand Platform 3 Bench",
            "latitude": 18.007200,
            "longitude": 79.558400,
            "contact_info": "Sports Desk",
            "safe_contact_method": "In-App Relay",
            "finder_full_name": aarav.full_name,
            "finder_email": aarav.email,
            "finder_phone": aarav.phone,
            "share_phone_with_owner": True,
            "return_option": "college_office",
            "collection_location": "Campus Security Lost & Found Counter",
            "status": "Found Report Submitted",
        },
    ]

    created_items = []
    for data in sample_items:
        img_path = os.path.join(upload_dir, data["image_filename"])
        cls = classify_item_image(img_path, data["title"], data["description"])
        item = Item(
            **data,
            ai_tags=", ".join(cls["tags"]),
            ai_dominant_color=cls["dominant_color"],
            ai_features=json.dumps(cls["features"]) if cls["features"] else None,
        )
        db.session.add(item)
        created_items.append(item)

    db.session.flush()

    for it in created_items:
        token = secrets.token_urlsafe(24)
        db.session.add(
            ItemQRCode(
                item_id=it.id,
                qr_token=token,
                qr_url=f"/qr/{token}",
            )
        )

    # 3. Precompute initial AI Smart Match scores across lost/found pairs
    lost_items = [i for i in created_items if i.report_type == "lost"]
    found_items = [i for i in created_items if i.report_type == "found"]
    for lost_i in lost_items:
        for found_i in found_items:
            if lost_i.user_id == found_i.user_id:
                continue
            scores = compute_match_scores(lost_i, found_i)
            m = Match(lost_item_id=lost_i.id, found_item_id=found_i.id, **scores)
            db.session.add(m)

    # 4. Seed one pending claim & ReturnRequest for Admin & Dashboard showcase
    claim = Claim(
        item_id=created_items[1].id,  # Found Blue Backpack
        matched_item_id=created_items[0].id,  # Lost Cobalt Backpack
        claimant_id=aarav.id,
        proof_description="My Physics 101 spiral notebook with my name 'Aarav Sharma' on the inside cover is inside the front pocket.",
        identifying_marks="Small metallic NASA pin on the upper strap.",
        status="pending",
    )
    db.session.add(claim)

    return_req = ReturnRequest(
        found_item_id=created_items[1].id,
        lost_item_id=created_items[0].id,
        owner_id=aarav.id,
        finder_id=priya.id,
        return_option="college_office",
        hidden_identifying_details="Inside front pocket is my Physics 101 notebook with name 'Aarav Sharma' and a metallic NASA pin on strap.",
        collection_location="Central Campus Security & Lost and Found Office, Block A",
        collection_datetime=(today + timedelta(days=1)).strftime("%Y-%m-%d 10:00 AM - 05:00 PM"),
        collection_instructions="Bring your Student ID card and verify the notebook inside.",
        status="Return Requested",
    )
    db.session.add(return_req)

    # 5. Seed Notifications & EmailLog
    db.session.add_all([
        Notification(
            user_id=aarav.id,
            title="AI Match Alert: Blue Waterproof Backpack",
            message="ReFind AI matched your Cobalt Blue Laptop Backpack with a found report at Central Library Reading Room.",
            link=f"/item/{created_items[0].id}",
            category="match",
        ),
        Notification(
            user_id=rohan.id,
            title="AI Match Alert: Tan/Brown Leather Wallet",
            message="ReFind AI detected a high visual and location match near Metro Station Concourse Gate 2.",
            link=f"/item/{created_items[2].id}",
            category="match",
        ),
        Notification(
            user_id=priya.id,
            title="New Ownership Claim Submitted",
            message="Aarav Sharma submitted a verification claim for 'Blue Waterproof Backpack near Reading Hall'.",
            link=f"/item/{created_items[1].id}",
            category="claim",
        ),
        EmailLog(
            recipient_email="aarav@student.edu",
            subject="[ReFind AI] High-Confidence Match Found for 'Cobalt Blue Laptop Backpack'",
            body="ReFind AI detected a matching found backpack at Central Library Reading Room. Log in to verify and claim.",
            status="logged_demo",
        ),
        SecureMessage(
            item_id=created_items[1].id,
            sender_id=aarav.id,
            recipient_id=priya.id,
            body="Hi Priya! I think this is my lost backpack. I submitted a verification claim with the NASA pin and notebook details.",
        ),
        SecureMessage(
            item_id=created_items[1].id,
            sender_id=priya.id,
            recipient_id=aarav.id,
            body="Hi Aarav, I deposited it at the Central Library Security Desk so it stays safe until Admin approves your claim!",
        ),
    ])

    db.session.commit()
