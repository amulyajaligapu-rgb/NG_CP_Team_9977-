import mimetypes
import os
import smtplib
from email.message import EmailMessage
from typing import Dict, Optional

from config import Config
from models import EmailLog, Item, Notification, ReturnRequest, User, db


def send_email_notification(
    recipient_email: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None,
    image_path: Optional[str] = None,
) -> str:
    """Send plain/HTML email with optional item photo via SMTP when configured, and always log to EmailLog."""
    status = "logged_demo"
    if Config.MAIL_SERVER and Config.MAIL_USERNAME and Config.MAIL_PASSWORD:
        try:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = Config.MAIL_DEFAULT_SENDER
            msg["To"] = recipient_email
            msg.set_content(body)

            if html_body:
                msg.add_alternative(html_body, subtype="html")
                if image_path and os.path.exists(image_path):
                    mime_type, _ = mimetypes.guess_type(image_path)
                    maintype, subtype = (mime_type or "image/jpeg").split("/", 1)
                    with open(image_path, "rb") as img_file:
                        msg.get_payload()[1].add_related(
                            img_file.read(),
                            maintype=maintype,
                            subtype=subtype,
                            cid="item_photo",
                            filename=os.path.basename(image_path),
                        )
            elif image_path and os.path.exists(image_path):
                mime_type, _ = mimetypes.guess_type(image_path)
                maintype, subtype = (mime_type or "image/jpeg").split("/", 1)
                with open(image_path, "rb") as img_file:
                    msg.add_attachment(
                        img_file.read(),
                        maintype=maintype,
                        subtype=subtype,
                        filename=os.path.basename(image_path),
                    )

            with smtplib.SMTP(Config.MAIL_SERVER, Config.MAIL_PORT, timeout=8) as server:
                if Config.MAIL_USE_TLS:
                    server.starttls()
                server.login(Config.MAIL_USERNAME, Config.MAIL_PASSWORD)
                server.send_message(msg)
            status = "sent_smtp"
        except Exception:
            status = "failed"

    log = EmailLog(
        recipient_email=recipient_email,
        subject=subject,
        body=body,
        status=status,
    )
    db.session.add(log)
    return status


def create_notification(
    user_id: int, title: str, message: str, link: str = "", category: str = "system"
) -> Notification:
    notif = Notification(
        user_id=user_id,
        title=title,
        message=message,
        link=link,
        category=category,
    )
    db.session.add(notif)
    return notif


def _item_photo_path(item: Item) -> Optional[str]:
    if not item or not item.image_filename:
        return None
    full = os.path.join(Config.UPLOAD_FOLDER, item.image_filename)
    return full if os.path.exists(full) else None


def notify_potential_match(lost_item: Item, found_item: Item, scores: Dict[str, float]) -> None:
    """Notify both the lost-item owner and finder when AI Smart Match exceeds threshold."""
    overall = scores["overall_score"]
    lost_owner = db.session.get(User, lost_item.user_id)
    found_owner = db.session.get(User, found_item.user_id)

    base_url = Config.APP_BASE_URL.rstrip("/")
    login_link = f"{base_url}/login"
    item_link = f"{base_url}/item/{found_item.id}"
    photo_url = (
        f"{base_url}/static/uploads/{found_item.image_filename}"
        if found_item.image_filename
        else "No photograph uploaded"
    )
    return_method = found_item.return_option_label()
    collection_loc = found_item.collection_location or found_item.location_name
    collection_dt = found_item.collection_datetime or "To be coordinated after ownership verification"
    photo_file = _item_photo_path(found_item)
    dist_km = scores.get("distance_km")
    is_nearby = bool(scores.get("is_nearby"))
    dist_text = ""
    if dist_km is not None:
        dist_label = f"{int(round(dist_km * 1000))}m" if dist_km < 1.0 else f"{dist_km} km"
        dist_text = f" ({dist_label} away" + (" — Nearby Location Match" if is_nearby else "") + ")"

    if lost_owner:
        create_notification(
            user_id=lost_owner.id,
            title=f"{'Nearby ' if is_nearby else ''}AI Match Alert ({overall}%): {found_item.title}",
            message=(
                f"ReFind AI found a {overall}% match for your lost '{lost_item.title}' "
                f"near {found_item.location_name}{dist_text}. Return method: {return_method}."
            ),
            link=f"/item/{found_item.id}",
            category="match",
        )
        plain_body = (
            f"Hello {lost_owner.full_name},\n\n"
            f"A possible match has been found on ReFind for your lost item!\n\n"
            f"Lost Item Name: {lost_item.title}\n"
            f"Matched Found Item: {found_item.title}\n"
            f"Item Photograph: {photo_url}\n"
            f"Possible Match Information: {overall}% Overall Match "
            f"(Image: {scores['image_score']}%, Category: {scores['category_score']}%, "
            f"Location: {scores['location_score']}%, Date: {scores['date_score']}%)\n"
            f"Finder's Return Method: {return_method}\n"
            f"Collection Location / Office Address: {collection_loc}\n"
            f"Collection Date & Time: {collection_dt}\n\n"
            f"How to Proceed:\n"
            f"1. Log in to ReFind at {login_link}\n"
            f"2. Open {item_link}\n"
            f"3. Submit your hidden identifying details to verify ownership and coordinate collection.\n\n"
            f"— Team ReFind"
        )
        html_body = (
            f"<h2>Possible Match Found on ReFind ({overall}%)</h2>"
            f"<p>Hello {lost_owner.full_name},</p>"
            f"<p><strong>Item Name:</strong> {lost_item.title} &rarr; Matched with <strong>{found_item.title}</strong></p>"
            f"<p><strong>Match Score:</strong> {overall}% (Image {scores['image_score']}%, "
            f"Category {scores['category_score']}%, Location {scores['location_score']}%, Date {scores['date_score']}%)</p>"
            f"<p><strong>Finder's Return Method:</strong> {return_method}<br>"
            f"<strong>Collection Location / Office Address:</strong> {collection_loc}<br>"
            f"<strong>Collection Date &amp; Time:</strong> {collection_dt}</p>"
            + (
                "<p><img src='cid:item_photo' alt='Matched Item' style='max-width:280px;border-radius:8px;'></p>"
                if photo_file
                else ""
            )
            + f"<p>Please <a href='{login_link}'>log in to ReFind</a> and open <a href='{item_link}'>this item</a> "
            f"to provide your hidden identifying details for ownership verification.</p>"
        )
        send_email_notification(
            recipient_email=lost_owner.email,
            subject=f"[ReFind AI] {overall}% Possible Match Found for '{lost_item.title}'",
            body=plain_body,
            html_body=html_body,
            image_path=photo_file,
        )

    if found_owner:
        create_notification(
            user_id=found_owner.id,
            title=f"{'Nearby ' if is_nearby else ''}Possible Owner Located ({overall}%): {lost_item.title}",
            message=(
                f"Your found item '{found_item.title}' scored a {overall}% AI match "
                f"with lost report '{lost_item.title}'{dist_text}."
            ),
            link=f"/item/{found_item.id}",
            category="match",
        )
        send_email_notification(
            recipient_email=found_owner.email,
            subject=f"[ReFind AI] {overall}% Possible Owner Match for '{found_item.title}'",
            body=(
                f"Hello {found_owner.full_name},\n\n"
                f"ReFind AI matched your found item '{found_item.title}' ({overall}% overall score) "
                f"with lost report '{lost_item.title}'.\n\n"
                f"Log in at {login_link} to review messages or verify ownership claims.\n"
                f"— Team ReFind"
            ),
        )


def notify_return_lifecycle_event(
    req: ReturnRequest, event_type: str, extra_note: str = ""
) -> None:
    """Send in-app notification + automatic email for return acceptance, scheduling, office dropoff, dispatch, delivery & return."""
    item = req.found_item
    owner = req.owner
    finder = req.finder
    base_url = Config.APP_BASE_URL.rstrip("/")
    item_link = f"{base_url}/item/{item.id}"
    login_link = f"{base_url}/login"
    photo_file = _item_photo_path(item)

    loc = req.collection_location or item.collection_location or item.location_name
    dt = req.collection_datetime or item.collection_datetime or "To be confirmed"
    instr = req.collection_instructions or item.return_instructions or "Follow on-screen verification steps."

    event_titles = {
        "return_requested": f"New Return Request for '{item.title}'",
        "accepted": f"Finder Accepted Return Request for '{item.title}'",
        "scheduled": f"Collection Appointment Confirmed for '{item.title}'",
        "office": f"Item Submitted to Lost and Found Office: '{item.title}'",
        "dispatched": f"Item Dispatched via Courier: '{item.title}'",
        "delivered": f"Item Marked Delivered: '{item.title}'",
        "returned": f"Item Successfully Returned: '{item.title}'",
    }
    subject = f"[ReFind] {event_titles.get(event_type, f'Return Status Updated: {item.title}')}"

    if event_type == "return_requested" and finder:
        create_notification(
            user_id=finder.id,
            title=f"Return Requested: {item.title}",
            message=f"{owner.full_name} requested to collect '{item.title}' and provided hidden identifying details for verification.",
            link=f"/item/{item.id}#return-workflow",
            category="claim",
        )
        send_email_notification(
            recipient_email=finder.email,
            subject=subject,
            body=(
                f"Hello {finder.full_name},\n\n"
                f"{owner.full_name} has submitted a return request for '{item.title}' ({req.option_label()}).\n"
                f"Please log in at {login_link} and review their private hidden identifying details at {item_link} "
                f"to verify ownership and coordinate return.\n\n— Team ReFind"
            ),
            image_path=photo_file,
        )
        return

    if owner:
        courier_block = ""
        if req.return_option == "delivery_courier" or req.courier_name or req.tracking_reference:
            courier_block = (
                f"Courier / Delivery Service: {req.courier_name or 'Manual arrangement'}\n"
                f"Tracking / Reference: {req.tracking_reference or 'N/A'}\n"
                f"Delivery Address Note: {req.delivery_address or 'Shared privately'}\n"
            )

        finder_contact_block = ""
        if req.ownership_verified and finder:
            f_name = item.finder_full_name or finder.full_name
            f_email = item.finder_email or finder.email
            f_phone = (
                (item.finder_phone or finder.phone)
                if item.share_phone_with_owner
                else "Hidden by finder (use email or ReFind In-App Messaging)"
            )
            finder_contact_block = (
                f"\nVerified Finder Details:\n"
                f"Finder Name: {f_name}\n"
                f"Finder Email: {f_email}\n"
                f"Finder Phone: {f_phone}\n"
            )

        body = (
            f"Hello {owner.full_name},\n\n"
            f"Status Update for '{item.title}': {req.status}\n"
            f"Return Method: {req.option_label()}\n"
            f"Collection Location / Office Address: {loc}\n"
            f"Collection Date & Time: {dt}\n"
            f"Instructions: {instr}\n"
            f"{courier_block}"
            f"{finder_contact_block}"
            + (f"Note: {extra_note}\n" if extra_note else "")
            + f"\nLog in to ReFind ({login_link}) and open {item_link} to view progress or message securely.\n"
            f"— Team ReFind"
        )
        create_notification(
            user_id=owner.id,
            title=f"{req.status}: {item.title}",
            message=f"Return method: {req.option_label()} • Location: {loc} • Date/Time: {dt}.",
            link=f"/item/{item.id}#return-workflow",
            category="claim",
        )
        send_email_notification(
            recipient_email=owner.email,
            subject=subject,
            body=body,
            image_path=photo_file,
        )

    if event_type == "returned" and finder:
        create_notification(
            user_id=finder.id,
            title=f"Successfully Returned: {item.title} (+50 pts)",
            message=f"Thank you! '{item.title}' was confirmed as Successfully Returned to {owner.full_name}.",
            link=f"/item/{item.id}",
            category="claim",
        )
        send_email_notification(
            recipient_email=finder.email,
            subject=subject,
            body=(
                f"Hello {finder.full_name},\n\n"
                f"'{item.title}' has been marked Successfully Returned to {owner.full_name}.\n"
                f"You earned +50 community reward points!\n— Team ReFind"
            ),
        )
