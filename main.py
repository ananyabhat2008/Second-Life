import os, json, uuid, sqlite3, datetime
from typing import Optional
from fastapi import FastAPI, APIRouter, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Paste your Gemini key between the quotes (or set the GEMINI_API_KEY environment variable).
# Without a key the app still works, it just skips the AI assessment.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or ""

BASE = os.path.dirname(os.path.abspath(__file__))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/uploads", StaticFiles(directory=UPLOADS), name="uploads")
api = APIRouter(prefix="/api")

# ---------------- Database ----------------
db = sqlite3.connect(os.path.join(BASE, "secondlife.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY)")

# Every column the frontend uses. Missing ones are added automatically,
# so an older secondlife.db keeps working.
COLUMNS = {
    "uploadedBy": "TEXT", "name": "TEXT", "description": "TEXT", "imageUrl": "TEXT",
    "condition": "TEXT", "location": "TEXT", "interestedUsers": "TEXT", "reuseStatus": "TEXT",
    "co2SavedKg": "REAL", "createdAt": "TEXT",
    "damageDescription": "TEXT", "recommendedAction": "TEXT", "materialType": "TEXT",
    "recoveryPathway": "TEXT", "processingStatus": "TEXT",
    "material": "TEXT", "reuseScore": "INTEGER", "bestUse": "TEXT", "aiNotes": "TEXT",
    "category": "TEXT", "weightKg": "REAL", "price": "REAL", "quantity": "INTEGER",
    "contact": "TEXT", "lat": "REAL", "lng": "REAL", "offers": "TEXT",
}
have = {r["name"] for r in db.execute("PRAGMA table_info(items)")}
for col, typ in COLUMNS.items():
    if col not in have:
        db.execute(f"ALTER TABLE items ADD COLUMN {col} {typ}")
db.commit()

def to_item(row):
    d = dict(row)
    d["interestedUsers"] = json.loads(d.get("interestedUsers") or "[]")
    d["offers"] = json.loads(d.get("offers") or "[]")
    return d

def get_row(item_id):
    row = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Item not found")
    return row

# ---------------- AI assessment ----------------
MATERIALS = ["wood", "brick", "tile", "glass", "metal", "other"]

PROMPT = f"""You assess a reusable item, usually salvaged construction/demolition material, from a photo.
Scoring guide for reuse_score (0-100):
- 80-100: intact, clean, no cracks/rot/rust, reusable as-is
- 50-79: minor damage, needs cleaning or small repair
- 20-49: significant damage, only suitable for downcycling
- 0-19: not reusable
Return ONLY JSON: {{"material": one of {MATERIALS}, "reuse_score": integer,
"best_use": "reuse as-is|refurbish|downcycle|dispose",
"notes": "one short sentence"}}"""

def analyze_image(data: bytes, mime: str, hint: str):
    """Returns a dict, or None if the AI is unavailable."""
    if not GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=GEMINI_API_KEY)
        r = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[types.Part.from_bytes(data=data, mime_type=mime), PROMPT + "\nUser says: " + hint],
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        out = json.loads(r.text)
        if out.get("material") not in MATERIALS:
            out["material"] = "other"
        out["reuse_score"] = max(0, min(100, int(out.get("reuse_score", 50))))
        return out
    except Exception as e:
        print("Gemini error:", e)
        return None

# ---------------- Routes the frontend expects ----------------
@api.get("/items")
def list_items():
    rows = db.execute("SELECT * FROM items ORDER BY createdAt DESC").fetchall()
    return [to_item(r) for r in rows]

@api.post("/items")
async def create_item(
    image: UploadFile = File(...),
    uploadedBy: str = Form(...), name: str = Form(...), description: str = Form(""),
    condition: str = Form("Good"), location: str = Form(...), co2SavedKg: float = Form(4.5),
    damageDescription: str = Form(""), recommendedAction: str = Form(""),
    materialType: str = Form(""), recoveryPathway: str = Form(""),
    processingStatus: str = Form("Not applicable"),
    category: str = Form("Others"), weightKg: float = Form(0), price: float = Form(0),
    quantity: int = Form(1), contact: str = Form(""),
    lat: Optional[float] = Form(None), lng: Optional[float] = Form(None),
):
    if weightKg <= 0:
        raise HTTPException(400, "Please enter a valid weight in kg.")
    if price < 0:
        raise HTTPException(400, "Price cannot be negative.")
    if category == "Hazardous waste":
        price = 0  # hazardous waste cannot be sold
    if image.content_type not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(400, "Please upload a JPG, PNG or WEBP image.")
    data = await image.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "Image must be smaller than 5 MB.")

    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[image.content_type]
    item_id = uuid.uuid4().hex
    filename = item_id + ext
    with open(os.path.join(UPLOADS, filename), "wb") as f:
        f.write(data)

    ai = analyze_image(data, image.content_type, f"{name}. {description} Condition: {condition}.")

    row = {
        "id": item_id, "uploadedBy": uploadedBy, "name": name, "description": description,
        "imageUrl": "/uploads/" + filename, "condition": condition, "location": location,
        "interestedUsers": "[]", "reuseStatus": "available", "co2SavedKg": co2SavedKg,
        "createdAt": datetime.datetime.utcnow().isoformat() + "Z",
        "damageDescription": damageDescription, "recommendedAction": recommendedAction,
        "materialType": materialType, "recoveryPathway": recoveryPathway,
        "processingStatus": processingStatus,
        "category": category, "weightKg": weightKg, "price": price, "quantity": max(1, quantity),
        "contact": contact, "lat": lat, "lng": lng, "offers": "[]",
        "material": ai["material"] if ai else "",
        "reuseScore": ai["reuse_score"] if ai else None,
        "bestUse": ai["best_use"] if ai else "", "aiNotes": ai["notes"] if ai else "",
    }
    cols = ",".join(row)
    marks = ",".join(":" + k for k in row)
    db.execute(f"INSERT INTO items({cols}) VALUES({marks})", row)
    db.commit()
    return to_item(get_row(item_id))

class InterestBody(BaseModel):
    userName: str

@api.post("/items/{item_id}/interest")
def add_interest(item_id: str, body: InterestBody):
    row = get_row(item_id)
    users = json.loads(row["interestedUsers"] or "[]")
    if body.userName not in users:
        users.append(body.userName)
    db.execute("UPDATE items SET interestedUsers=? WHERE id=?", (json.dumps(users), item_id))
    db.commit()
    return to_item(get_row(item_id))

class OfferBody(BaseModel):
    userName: str
    amount: float

@api.post("/items/{item_id}/offer")
def make_offer(item_id: str, body: OfferBody):
    row = get_row(item_id)
    if row["category"] == "Hazardous waste":
        raise HTTPException(400, "Hazardous waste cannot be sold or bid on.")
    if row["reuseStatus"] != "available":
        raise HTTPException(400, "This item is no longer available.")
    if body.amount < 0:
        raise HTTPException(400, "Enter a valid amount.")
    offers = json.loads(row["offers"] or "[]")
    offers.append({"user": body.userName, "amount": body.amount})
    db.execute("UPDATE items SET offers=? WHERE id=?", (json.dumps(offers), item_id))
    db.commit()
    return to_item(get_row(item_id))

class UpdateBody(BaseModel):
    reuseStatus: Optional[str] = None        # "reused" or "sold"
    processingStatus: Optional[str] = None   # "In Progress", "Collected", ...

@api.patch("/items/{item_id}")
def update_item(item_id: str, body: UpdateBody):
    get_row(item_id)
    if body.reuseStatus is not None:
        db.execute("UPDATE items SET reuseStatus=? WHERE id=?", (body.reuseStatus, item_id))
    if body.processingStatus is not None:
        db.execute("UPDATE items SET processingStatus=? WHERE id=?", (body.processingStatus, item_id))
    db.commit()
    return to_item(get_row(item_id))

@api.delete("/items/{item_id}")
def delete_item(item_id: str):
    get_row(item_id)
    db.execute("DELETE FROM items WHERE id=?", (item_id,))
    db.commit()
    return Response(status_code=204)

app.include_router(api)

@app.get("/")
def home():
    return FileResponse(os.path.join(BASE, "index.html"))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
