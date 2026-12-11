import csv, io, os, secrets, sqlite3, time, uuid
from collections import defaultdict
from functools import wraps
from pathlib import Path
from urllib.parse import quote
from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, abort, Response)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = BASE_DIR / "zazoua.db"

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-secret-key-before-deploying")
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
CONDITIONS = ("زيرو", "مستعملة")
TRANSMISSIONS = ("أوتوماتيك", "مانيوال")
FUELS = ("بنزين", "ديزل", "كهرباء", "هايبرد")
LEAD_STATUSES = ("جديد", "تم الاتصال", "لم يرد", "تم البيع", "ملغي")
SETTING_KEYS = ("store_name", "whatsapp", "phone", "address", "hours", "facebook", "instagram",
                "map_embed", "hero_title", "hero_text", "about_text", "contact_text")
# ترتيب ظهور السيارات: المباعة في الآخر، والمميزة الأول، وبعدين الترتيب اليدوي
CAR_ORDER = "sold ASC, featured DESC, sort_order ASC, id DESC"
PRICE_SQL = "CAST(REPLACE(REPLACE(price, ',', ''), ' ', '') AS INTEGER)"
LOGIN_ATTEMPTS = defaultdict(list)
MAX_ATTEMPTS, ATTEMPT_WINDOW = 5, 15 * 60


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def digits(value):
    return "".join(ch for ch in (value or "") if ch.isdigit())


def ensure_column(con, table, column, decl):
    cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS cars (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL, brand TEXT NOT NULL, model_year INTEGER,
            price TEXT NOT NULL, condition TEXT NOT NULL DEFAULT 'مستعملة',
            mileage TEXT DEFAULT '', transmission TEXT DEFAULT 'أوتوماتيك',
            fuel TEXT DEFAULT 'بنزين', color TEXT DEFAULT '', description TEXT DEFAULT '',
            image TEXT DEFAULT '', featured INTEGER DEFAULT 0, status INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        ensure_column(con, "cars", "sold", "INTEGER DEFAULT 0")
        ensure_column(con, "cars", "sort_order", "INTEGER DEFAULT 0")
        con.execute("""CREATE TABLE IF NOT EXISTS car_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT, car_id INTEGER NOT NULL,
            filename TEXT NOT NULL, FOREIGN KEY(car_id) REFERENCES cars(id))""")
        con.execute("""INSERT INTO car_images(car_id, filename)
            SELECT id, image FROM cars WHERE image <> '' AND id NOT IN (SELECT car_id FROM car_images)""")
        con.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, car_id INTEGER,
            customer_name TEXT NOT NULL, phone TEXT NOT NULL, message TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(car_id) REFERENCES cars(id))""")
        ensure_column(con, "leads", "status", "TEXT DEFAULT 'جديد'")
        con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        defaults = {
            "store_name": "Auto Car", "whatsapp": "201000000000",
            "phone": "01000000000", "address": "القاهرة، مصر",
            "hours": "السبت - الخميس: 10 ص - 9 م", "facebook": "", "instagram": "", "map_embed": "",
            "hero_title": "اختار عربيتك بثقة", "hero_text": "سيارات زيرو ومستعملة مختارة بعناية، وأسعار واضحة من أول يوم.",
            "about_text": "Auto Car معرض بيختار كل عربية بعناية، ويهمنا إن العميل يخرج بعربية تناسبه وبسعر واضح.",
            "contact_text": "ابعتلنا استفسارك وهنرد عليك في أقرب وقت، أو احجز معاينة للعربية اللي عجبتك.",
        }
        for k, v in defaults.items():
            con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        # تحديث الاسم للمعرض الحالي لو لسه بالاسم القديم
        con.execute("UPDATE settings SET value='Auto Car' WHERE key='store_name' AND value IN ('Auto Car للسيارات','زعزوعة للسيارات')")
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('admin_hash',?)",
                    (generate_password_hash(os.environ.get("ADMIN_PASSWORD", "admin12345")),))


def settings():
    with db() as con:
        return {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM settings")}


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf_token", "")):
            abort(400)


@app.context_processor
def inject_globals():
    return {"site": settings(), "csrf_token": csrf_token}


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_images(files):
    files = [f for f in files if f and f.filename]
    for f in files:
        if not allowed_file(f.filename):
            raise ValueError("صيغة الصورة غير مدعومة: " + f.filename + ". استخدم JPG أو PNG أو WEBP.")
    names = []
    for f in files:
        ext = secure_filename(f.filename).rsplit(".", 1)[1].lower()
        name = f"{uuid.uuid4().hex}.{ext}"
        f.save(UPLOAD_DIR / name)
        names.append(name)
    return names


def refresh_cover(con, car_id):
    cover = con.execute("SELECT filename FROM car_images WHERE car_id=? ORDER BY id LIMIT 1", (car_id,)).fetchone()
    con.execute("UPDATE cars SET image=? WHERE id=?", (cover["filename"] if cover else "", car_id))


@app.errorhandler(400)
def bad_request(_):
    return "انتهت صلاحية الصفحة. حدّث الصفحة وحاول تاني.", 400


@app.errorhandler(404)
def not_found(_):
    return render_template("404.html"), 404


# ---------- الموقع العام ----------

@app.route("/")
def home():
    with db() as con:
        featured = con.execute(f"SELECT * FROM cars WHERE status=1 ORDER BY {CAR_ORDER} LIMIT 6").fetchall()
        available = con.execute("SELECT COUNT(*) FROM cars WHERE status=1 AND sold=0").fetchone()[0]
        sold = con.execute("SELECT COUNT(*) FROM cars WHERE status=1 AND sold=1").fetchone()[0]
        hero_row = con.execute("""SELECT cars.* FROM cars WHERE status=1 AND sold=0 AND image<>''
            ORDER BY featured DESC, sort_order ASC, id DESC LIMIT 1""").fetchone()
    return render_template("index.html", cars=featured, available=available, sold=sold, hero_car=hero_row)


@app.route("/cars")
def cars():
    a = request.args
    q = a.get("q", "").strip()
    sql = "SELECT * FROM cars WHERE status=1"
    params = []
    if q:
        sql += " AND (title LIKE ? OR brand LIKE ? OR CAST(model_year AS TEXT) LIKE ?)"
        params += [f"%{q}%"] * 3
    if a.get("condition") in CONDITIONS:
        sql += " AND condition=?"; params.append(a["condition"])
    if a.get("brand"):
        sql += " AND brand=?"; params.append(a["brand"])
    if a.get("transmission") in TRANSMISSIONS:
        sql += " AND transmission=?"; params.append(a["transmission"])
    if a.get("fuel") in FUELS:
        sql += " AND fuel=?"; params.append(a["fuel"])
    if digits(a.get("min_price")):
        sql += f" AND {PRICE_SQL} >= ?"; params.append(int(digits(a.get("min_price"))))
    if digits(a.get("max_price")):
        sql += f" AND {PRICE_SQL} <= ?"; params.append(int(digits(a.get("max_price"))))
    if digits(a.get("year_from")):
        sql += " AND model_year >= ?"; params.append(int(digits(a.get("year_from"))))
    sql += f" ORDER BY {CAR_ORDER}"
    with db() as con:
        rows = con.execute(sql, params).fetchall()
        brands = [r["brand"] for r in con.execute("SELECT DISTINCT brand FROM cars WHERE status=1 ORDER BY brand")]
    return render_template("cars.html", cars=rows, brands=brands, q=q,
                           conditions=CONDITIONS, transmissions=TRANSMISSIONS, fuels=FUELS)


@app.route("/car/<int:car_id>")
def car_detail(car_id):
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=? AND status=1", (car_id,)).fetchone()
        if not car:
            abort(404)
        rows = con.execute("SELECT filename FROM car_images WHERE car_id=? ORDER BY id", (car_id,)).fetchall()
        price_int = int(digits(car["price"]) or 0)
        similar = con.execute(f"""SELECT * FROM cars WHERE status=1 AND id<>? AND
            (brand=? OR ABS({PRICE_SQL} - ?) <= 150000) ORDER BY sold ASC, id DESC LIMIT 3""",
            (car_id, car["brand"], price_int)).fetchall()
    images = [r["filename"] for r in rows] or ([car["image"]] if car["image"] else [])
    return render_template("car_detail.html", car=car, images=images, similar=similar)


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.post("/inquiry/<int:car_id>")
def inquiry(car_id):
    name = request.form.get("customer_name", "").strip()
    phone = request.form.get("phone", "").strip()
    message = request.form.get("message", "").strip()
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=? AND status=1", (car_id,)).fetchone()
        if not car:
            abort(404)
        if not name or not phone:
            flash("اكتب الاسم ورقم الهاتف لإرسال الطلب.", "error")
            return redirect(url_for("car_detail", car_id=car_id))
        con.execute("INSERT INTO leads(car_id,customer_name,phone,message) VALUES(?,?,?,?)",
                    (car_id, name, phone, message))
    wa = settings().get("whatsapp", "")
    text = f"مرحباً، أنا {name}. مهتم بالسيارة: {car['title']} - السعر: {car['price']} جنيه. هاتفي: {phone}. {message}"
    return redirect(f"https://wa.me/{wa}?text={quote(text)}")


# ---------- الإدارة ----------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        now = time.time()
        attempts = [t for t in LOGIN_ATTEMPTS[ip] if now - t < ATTEMPT_WINDOW]
        LOGIN_ATTEMPTS[ip] = attempts
        if len(attempts) >= MAX_ATTEMPTS:
            flash("محاولات كتير غلط. استنى 15 دقيقة وجرب تاني.", "error")
            return render_template("admin_login.html"), 429
        if check_password_hash(settings().get("admin_hash", ""), request.form.get("password", "")):
            LOGIN_ATTEMPTS.pop(ip, None)
            session["admin"] = True
            return redirect(request.args.get("next") or url_for("admin_dashboard"))
        attempts.append(now)
        LOGIN_ATTEMPTS[ip] = attempts
        flash("كلمة المرور غير صحيحة.", "error")
    return render_template("admin_login.html")


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/admin")
@login_required
def admin_dashboard():
    with db() as con:
        stats = {
            "cars": con.execute("SELECT COUNT(*) FROM cars").fetchone()[0],
            "active": con.execute("SELECT COUNT(*) FROM cars WHERE status=1 AND sold=0").fetchone()[0],
            "sold": con.execute("SELECT COUNT(*) FROM cars WHERE sold=1").fetchone()[0],
            "new_leads": con.execute("SELECT COUNT(*) FROM leads WHERE status='جديد'").fetchone()[0],
        }
        leads = con.execute("""SELECT leads.*, cars.title AS car_title FROM leads
            LEFT JOIN cars ON cars.id=leads.car_id ORDER BY leads.id DESC LIMIT 8""").fetchall()
        car_rows = con.execute("SELECT * FROM cars ORDER BY sort_order ASC, id DESC").fetchall()
    return render_template("admin_dashboard.html", stats=stats, leads=leads, cars=car_rows)


@app.route("/admin/cars/new", methods=["GET", "POST"])
@app.route("/admin/cars/<int:car_id>/edit", methods=["GET", "POST"])
@login_required
def admin_car_form(car_id=None):
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=?", (car_id,)).fetchone() if car_id else None
        if car_id and not car:
            abort(404)
        images = con.execute("SELECT id, filename FROM car_images WHERE car_id=? ORDER BY id",
                             (car_id,)).fetchall() if car else []
    if request.method == "POST":
        form = request.form
        title, brand, price = form.get("title", "").strip(), form.get("brand", "").strip(), form.get("price", "").strip()
        if not title or not brand or not price:
            flash("الاسم والماركة والسعر حقول مطلوبة.", "error")
            return redirect(request.url)
        try:
            new_files = save_images(request.files.getlist("images"))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(request.url)
        values = (title, brand, form.get("model_year") or None, price,
                  form.get("condition", "مستعملة"), form.get("mileage", ""),
                  form.get("transmission", "أوتوماتيك"), form.get("fuel", "بنزين"),
                  form.get("color", ""), form.get("description", ""),
                  1 if form.get("featured") else 0, 1 if form.get("status") else 0,
                  1 if form.get("sold") else 0)
        with db() as con:
            if car:
                con.execute("""UPDATE cars SET title=?,brand=?,model_year=?,price=?,condition=?,
                    mileage=?,transmission=?,fuel=?,color=?,description=?,featured=?,status=?,sold=? WHERE id=?""",
                    values + (car_id,))
                target = car_id
            else:
                cur = con.execute("""INSERT INTO cars(title,brand,model_year,price,condition,mileage,
                    transmission,fuel,color,description,featured,status,sold,sort_order)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,(SELECT COALESCE(MIN(sort_order),0)-1 FROM cars))""", values)
                target = cur.lastrowid
            for name in new_files:
                con.execute("INSERT INTO car_images(car_id, filename) VALUES(?,?)", (target, name))
            refresh_cover(con, target)
        flash("تم حفظ بيانات السيارة بنجاح.", "success")
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_car_form.html", car=car, images=images)


@app.post("/admin/cars/<int:car_id>/toggle/<field>")
@login_required
def admin_car_toggle(car_id, field):
    if field not in ("sold", "status", "featured"):
        abort(404)
    with db() as con:
        if not con.execute("SELECT 1 FROM cars WHERE id=?", (car_id,)).fetchone():
            abort(404)
        con.execute(f"UPDATE cars SET {field} = 1 - {field} WHERE id=?", (car_id,))
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/cars/<int:car_id>/move/<direction>")
@login_required
def admin_car_move(car_id, direction):
    if direction not in ("up", "down"):
        abort(404)
    with db() as con:
        ids = [r["id"] for r in con.execute("SELECT id FROM cars ORDER BY sort_order ASC, id DESC")]
        if car_id not in ids:
            abort(404)
        i = ids.index(car_id)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for pos, cid in enumerate(ids):
            con.execute("UPDATE cars SET sort_order=? WHERE id=?", (pos, cid))
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/cars/<int:car_id>/images/<int:img_id>/delete")
@login_required
def admin_image_delete(car_id, img_id):
    with db() as con:
        row = con.execute("SELECT filename FROM car_images WHERE id=? AND car_id=?", (img_id, car_id)).fetchone()
        if not row:
            abort(404)
        con.execute("DELETE FROM car_images WHERE id=?", (img_id,))
        refresh_cover(con, car_id)
    (UPLOAD_DIR / row["filename"]).unlink(missing_ok=True)
    flash("تم حذف الصورة.", "success")
    return redirect(url_for("admin_car_form", car_id=car_id))


@app.post("/admin/cars/<int:car_id>/delete")
@login_required
def admin_car_delete(car_id):
    with db() as con:
        files = [r["filename"] for r in con.execute("SELECT filename FROM car_images WHERE car_id=?", (car_id,))]
        con.execute("DELETE FROM car_images WHERE car_id=?", (car_id,))
        con.execute("DELETE FROM cars WHERE id=?", (car_id,))
        con.execute("UPDATE leads SET car_id=NULL WHERE car_id=?", (car_id,))
    for f in files:
        (UPLOAD_DIR / f).unlink(missing_ok=True)
    flash("تم حذف السيارة.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/leads")
@login_required
def admin_leads():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sql = """SELECT leads.*, cars.title AS car_title FROM leads
             LEFT JOIN cars ON cars.id=leads.car_id WHERE 1=1"""
    params = []
    if status in LEAD_STATUSES:
        sql += " AND leads.status=?"; params.append(status)
    if q:
        sql += " AND (leads.customer_name LIKE ? OR leads.phone LIKE ?)"; params += [f"%{q}%"] * 2
    sql += " ORDER BY leads.id DESC LIMIT 300"
    with db() as con:
        leads = con.execute(sql, params).fetchall()
    return render_template("admin_leads.html", leads=leads, statuses=LEAD_STATUSES, status=status, q=q)


@app.post("/admin/leads/<int:lead_id>/status")
@login_required
def admin_lead_status(lead_id):
    status = request.form.get("status", "")
    if status not in LEAD_STATUSES:
        abort(400)
    with db() as con:
        con.execute("UPDATE leads SET status=? WHERE id=?", (status, lead_id))
    return redirect(url_for("admin_leads"))


@app.post("/admin/leads/<int:lead_id>/delete")
@login_required
def admin_lead_delete(lead_id):
    with db() as con:
        con.execute("DELETE FROM leads WHERE id=?", (lead_id,))
    flash("تم حذف الطلب.", "success")
    return redirect(url_for("admin_leads"))


@app.get("/admin/leads/export")
@login_required
def admin_leads_export():
    with db() as con:
        rows = con.execute("""SELECT leads.created_at, leads.customer_name, leads.phone, leads.status,
            leads.message, cars.title AS car_title FROM leads LEFT JOIN cars ON cars.id=leads.car_id
            ORDER BY leads.id DESC""").fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["التاريخ", "الاسم", "الهاتف", "الحالة", "السيارة", "الرسالة"])
    for r in rows:
        w.writerow([r["created_at"], r["customer_name"], r["phone"], r["status"] or "جديد",
                    r["car_title"] or "سيارة محذوفة", r["message"]])
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=leads.csv"})


@app.route("/admin/settings", methods=["GET", "POST"])
@login_required
def admin_settings():
    if request.method == "POST":
        new_password = request.form.get("new_password", "").strip()
        if new_password and len(new_password) < 8:
            flash("كلمة المرور الجديدة يجب ألا تقل عن 8 أحرف.", "error")
            return redirect(url_for("admin_settings"))
        with db() as con:
            for key in SETTING_KEYS:
                con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, request.form.get(key, "").strip()))
            if new_password:
                con.execute("UPDATE settings SET value=? WHERE key='admin_hash'",
                            (generate_password_hash(new_password),))
        flash("تم تحديث إعدادات الموقع.", "success")
        return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", s=settings())


init_db()
if __name__ == "__main__":
    app.run(debug=True)
