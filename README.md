# ReFind – AI-Based Lost and Found System

ReFind is a full-stack Flask web application that connects people who lost belongings with finders using **AI image similarity matching**, **AI category classification**, **OpenStreetMap location matching**, and **verified claim workflows**.

## Features Implemented

- **9+ Responsive Web Pages**: Home, Register, Login, Forgot Password, User Dashboard, Report Lost Item, Report Found Item, Search Items (with OpenStreetMap markers), Item Detail & Match Explorer, Admin Dashboard, About, and Contact.
- **AI Smart Match Score (Unique Feature)**:
  - **Image Similarity (%)**: Perceptual difference hash (dHash), 64-bin RGB color histogram cosine similarity, and 4x4 spatial color grid similarity via Pillow.
  - **Category & Text Similarity (%)**: Exact/related category matching + keyword token overlap.
  - **Location Similarity (%)**: Haversine GPS distance + location name overlap.
  - **Date Similarity (%)**: Chronological relevance between lost and found dates.
  - **Overall Match Score (%)**: Weighted composite ranked best-first.
- **AI Image Auto-Classifier (`/api/ai/classify`)**: Automatically suggests item category, dominant color, and tags when uploading an item photo.
- **Automated Notifications & Email Logging**: High-confidence matches trigger in-app notifications and email alerts (via SMTP if configured, or audited in the Admin Email Log in demo mode).
- **Verified Claim Workflow**: Claimants submit identifying proof; administrators review and approve/reject claims before handover.

## Quick Start

1. Install dependencies:
   ```bash
   python -m pip install -r requirements.txt
   ```
2. Run the application:
   ```bash
   python app.py
   ```
3. Open your browser at: `http://127.0.0.1:5000`

## Demo Accounts (Pre-seeded)

- **Student User**: `aarav@student.edu` / `Student@123`
- **Admin User**: `admin@refind.edu` / `Admin@123`

*(Or click the 1-Click Demo Login buttons on the Login page.)*
